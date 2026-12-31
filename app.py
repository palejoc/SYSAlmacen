import io
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

import click
import pymysql
from dotenv import load_dotenv
from flask import (
    Flask, abort, flash, g, redirect, render_template, request,
    send_file, session, url_for,
)
from markupsafe import escape
from PIL import Image, ImageOps
from werkzeug.security import check_password_hash, generate_password_hash

import catalog
import database
import stock
from woo import Woo, WooError

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
SECRET_KEY = os.getenv("ALMACEN_SECRET_KEY", "")
if len(SECRET_KEY) < 32:
    raise RuntimeError("Configura ALMACEN_SECRET_KEY con al menos 32 caracteres en .env.")

DATA_DIR = ROOT / os.getenv("ALMACEN_DATA_DIR", "data")
DB = DATA_DIR / "almacen.sqlite3"
DB_DRIVER = os.getenv("ALMACEN_DB_DRIVER", "sqlite").strip().lower()
if DB_DRIVER not in {"sqlite", "mysql"}:
    raise RuntimeError("ALMACEN_DB_DRIVER debe ser sqlite o mysql.")
if DB_DRIVER == "mysql" and not os.getenv("ALMACEN_DB_PASSWORD"):
    raise RuntimeError("Configura ALMACEN_DB_PASSWORD en .env para usar MySQL.")
MAX_PHOTOS = 8
IMAGE_LIMIT = 8 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 36_000_000
app = Flask(__name__)
app.config.update(
    SECRET_KEY=SECRET_KEY,
    TRUSTED_HOSTS=[host.strip() for host in os.getenv("ALMACEN_TRUSTED_HOSTS", "localhost,127.0.0.1").split(",")],
    SESSION_COOKIE_NAME="sysalmacen_session",
    SESSION_COOKIE_SECURE=os.getenv("ALMACEN_HTTPS") == "1",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=10),
    MAX_CONTENT_LENGTH=65 * 1024 * 1024,
    MAX_FORM_PARTS=256,
    CURRENCY=os.getenv("ALMACEN_CURRENCY", "PEN"),
    WOO_NEW_STATUS=os.getenv("WOO_NEW_STATUS", "draft"),
    **{name: os.getenv(name, "") for name in ("WOO_URL", "WOO_KEY", "WOO_SECRET", "WP_USER", "WP_APP_PASSWORD")},
)
catalog_lock = Lock()
orders_lock = Lock()
orders_wakeup = Event()
auth_lock = Lock()
auth_attempts = {}
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(32))
FIELDS = ("name", "price_cents", "stock", "category", "size", "color", "description")


def connect():
    return database.MySQLConnection() if DB_DRIVER == "mysql" else database.sqlite_connection(DB)


if DB_DRIVER == "sqlite":
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        catalog.migrate(connection, ROOT)


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


@app.before_request
def require_session():
    if request.endpoint in {"static", "health"} or request.endpoint is None:
        return
    if request.endpoint != "login" and not session.get("login"):
        return redirect(url_for("login"))
    if request.method == "POST":
        token = session.get("csrf", "")
        if not token or not secrets.compare_digest(token.encode(), request.form.get("csrf", "").encode()):
            abort(400)


@app.after_request
def response_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' blob: https:; media-src https:; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'self'"
    )
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response


@app.context_processor
def template_values():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return {
        "csrf": session["csrf"], "currency": app.config["CURRENCY"],
        "woo_configured": all(app.config[name] for name in (
            "WOO_URL", "WOO_KEY", "WOO_SECRET", "WP_USER", "WP_APP_PASSWORD"
        )),
    }


@app.errorhandler(413)
def upload_limit(error):
    return render_template("error.html", message="La carga es demasiado grande. Sube hasta 8 fotos de 8 MB cada una."), 413


@app.get("/health")
def health():
    try:
        if DB_DRIVER == "mysql":
            database.mysql_schema(db())
        db().execute("SELECT id FROM admin LIMIT 1").fetchone()
    except (pymysql.Error, ValueError) as error:
        app.logger.warning("MySQL no disponible para el chequeo de salud (%s).", error.args[0])
        return {"service": "sysalmacen", "status": "unavailable"}, 503
    return {"service": "sysalmacen", "status": "ok"}


@app.errorhandler(pymysql.OperationalError)
@app.errorhandler(pymysql.InterfaceError)
def mysql_unavailable(error):
    app.logger.warning("No se pudo acceder a MySQL de SYSAlmacen (%s).", error.args[0])
    return render_template("error.html", message="La base de datos no está disponible. Intenta nuevamente."), 503


@app.route("/entrar", methods=["GET", "POST"])
def login():
    if session.get("login"):
        return redirect(url_for("index"))
    if request.method == "POST":
        address = request.remote_addr or ""
        now = monotonic()
        with auth_lock:
            for key in list(auth_attempts):
                if auth_attempts[key][0] <= now:
                    del auth_attempts[key]
            until, count = auth_attempts.get(address, (now + 300, 0))
            if count >= 10:
                return render_template("login.html", error="Espera unos minutos antes de volver a intentar."), 429
            auth_attempts[address] = (until, count + 1)
        admin = db().execute("SELECT username, password_hash FROM admin").fetchone()
        password = request.form.get("password", "")
        valid = len(password) <= 256 and check_password_hash(admin["password_hash"] if admin else DUMMY_HASH, password)
        if admin and valid and request.form.get("username", "").strip().casefold() == admin["username"]:
            with auth_lock:
                auth_attempts.pop(address, None)
            session.clear()
            session["login"] = True
            session["username"] = admin["username"]
            session.permanent = True
            return redirect(url_for("index"))
        return render_template("login.html", error="Revisa tu usuario y contraseña."), 401
    return render_template("login.html")


@app.post("/salir")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/")
def index():
    if request.args:
        return inventory()
    summary = inventory_summary()
    recent = db().execute(
        """SELECT products.*, inventory_items.location, inventory_items.minimum,
           (SELECT photo_id FROM photos WHERE product_id = products.id ORDER BY position LIMIT 1) AS cover
           FROM products LEFT JOIN inventory_items ON products.id = inventory_items.product_id
           ORDER BY products.id DESC LIMIT 7"""
    ).fetchall()
    gallery = db().execute(
        """SELECT p.id, p.name, p.price_cents,
           (SELECT photo_id FROM photos WHERE product_id = p.id ORDER BY position LIMIT 1) AS cover
           FROM products p WHERE EXISTS (SELECT 1 FROM photos WHERE product_id = p.id)
           ORDER BY p.id DESC LIMIT 4"""
    ).fetchall()
    return render_template("dashboard.html", summary=summary, recent=recent, gallery=gallery,
                           activity=inventory_activity())


def inventory_activity():
    today = datetime.now(timezone.utc).date()
    first = today - timedelta(days=6)
    rows = db().execute(
        """SELECT substr(created_at, 1, 10) AS day,
           SUM(CASE WHEN quantity > 0 THEN quantity ELSE 0 END) AS received,
           SUM(CASE WHEN quantity < 0 THEN -quantity ELSE 0 END) AS removed
           FROM stock_movements WHERE created_at >= ? AND created_at < ?
           GROUP BY substr(created_at, 1, 10)""",
        (first.isoformat(), (today + timedelta(days=1)).isoformat()),
    ).fetchall()
    daily = {row["day"]: (row["received"], row["removed"]) for row in rows}
    return [(day, *daily.get(day.isoformat(), (0, 0)))
            for day in (first + timedelta(days=offset) for offset in range(7))]


def inventory_summary():
    return db().execute(
        """SELECT count(*) AS products, coalesce(sum(stock), 0) AS units,
           count(CASE WHEN synced_revision = revision AND sync_error IS NULL THEN 1 END) AS synced,
           count(CASE WHEN stock = 0 THEN 1 END) AS out_of_stock,
           count(CASE WHEN stock > 0 AND minimum > 0 AND stock <= minimum THEN 1 END) AS low_with_stock,
           coalesce(sum(stock * cost_cents), 0) AS value
           FROM products LEFT JOIN inventory_items ON products.id = inventory_items.product_id"""
    ).fetchone()


@app.get("/productos")
def inventory():
    query = request.args.get("q", "").strip()[:120]
    filter_by = request.args.get("estado", "")
    page = request.args.get("pagina", 1, type=int)
    terms = ["1 = 1"]
    args = []
    if query:
        fields = ("concat_ws(' ', name, sku, category, size, color, location)" if DB_DRIVER == "mysql"
                  else "name || ' ' || sku || ' ' || category || ' ' || size || ' ' || color || ' ' || coalesce(location, '')")
        terms.append(f"instr(lower({fields}), lower(?)) > 0")
        args.append(query)
    if filter_by == "pendientes":
        terms.append("(synced_revision IS NULL OR synced_revision <> revision OR sync_error IS NOT NULL)")
    if filter_by == "sin-stock":
        terms.append("stock = 0")
    if filter_by == "reponer":
        terms.append("minimum > 0 AND stock <= minimum")
    condition = " AND ".join(terms)
    origin = "FROM products LEFT JOIN inventory_items ON products.id = inventory_items.product_id"
    total = db().execute(f"SELECT count(*) AS total {origin} WHERE {condition}", args).fetchone()["total"]
    pages = max(1, (total + 23) // 24)
    page = max(1, min(page, pages))
    products = db().execute(
        f"""SELECT products.*, inventory_items.location, inventory_items.minimum,
             (SELECT photo_id FROM photos WHERE photos.product_id = products.id
             ORDER BY position LIMIT 1) AS cover {origin} WHERE {condition}
             ORDER BY id DESC LIMIT 24 OFFSET ?""",
        [*args, (page - 1) * 24],
    ).fetchall()
    return render_template("inventory.html", products=products, total=total,
                           query=query, filter_by=filter_by, page=page, pages=pages)


@app.route("/catalogo/<kind>", methods=["GET", "POST"])
def catalog_entries(kind):
    if kind not in catalog.KINDS:
        abort(404)
    error = None
    form_source = request.form if request.method == "POST" else request.args
    edit_id = form_source.get("editar", type=int) if kind == "template" else None
    entries = catalog.groups(db())[kind]
    editing = next((entry for entry in entries if entry["id"] == edit_id), None)
    if edit_id and editing is None:
        abort(404)
    if request.method == "POST":
        try:
            if editing and request.form.get("action") == "delete":
                catalog.delete_template(db(), edit_id)
                flash("Plantilla eliminada. Las fichas conservan su descripción guardada.")
            elif kind == "template" and request.form.get("action") == "default":
                with db() as connection:
                    template_id = request.form.get("template_id", type=int)
                    if not connection.execute(
                        "SELECT 1 FROM catalog_entries WHERE kind = 'template' AND id = ?", (template_id,),
                    ).fetchone():
                        abort(404)
                    connection.execute("UPDATE catalog_entries SET is_default = 0 WHERE kind = 'template'")
                    connection.execute("UPDATE catalog_entries SET is_default = 1 WHERE id = ?", (template_id,))
                flash("Plantilla predeterminada actualizada.")
            else:
                catalog.save_entry(db(), kind, request.form, edit_id)
                flash(f"{catalog.KINDS[kind][1]} guardada." if kind != "attribute" else "Atributo guardado.")
            return redirect(url_for("catalog_entries", kind=kind))
        except database.INTEGRITY_ERRORS:
            error = "Ya existe un registro con ese nombre."
        except ValueError as exception:
            error = str(exception)
    values = request.form if request.method == "POST" else dict(
        editing or {}, default=bool(editing and editing["is_default"]), html=bool(editing and editing["is_html"]),
    )
    return render_template("catalog.html", kind=kind, labels=catalog.KINDS[kind], editing=editing,
                           entries=entries, values=values, error=error)


@app.post("/plantillas/vista-previa")
def template_preview():
    body = request.form.get("html", "")
    if len(body) > 20000:
        abort(413)
    return {"html": catalog.HTML_CLEANER.clean(body)}


def product_or_404(product_id):
    product = db().execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if product is None:
        abort(404)
    return product


def photo_list(product_id, with_content=False):
    columns = "*" if with_content else "photo_id, position"
    return db().execute(
        f"SELECT {columns} FROM photos WHERE product_id = ? ORDER BY position", (product_id,),
    ).fetchall()


def form_values():
    values = {name: request.form.get(name, "").strip() for name in (
        "name", "price", "stock", "category", "size", "color", "description"
    )}
    description_limit = 20000 if request.form.get("description_html") == "1" else 5000
    for field, limit in (("name", 150), ("category", 80), ("size", 50), ("color", 50), ("description", description_limit)):
        if len(values[field]) > limit:
            raise ValueError(f"Un campo de texto supera el máximo de {limit} caracteres.")
    if not values["name"]:
        raise ValueError("Escribe el nombre del producto.")
    values["price_cents"] = price_in_cents(values["price"])
    values["stock"] = stock_units(values["stock"])
    return values


def price_in_cents(raw):
    price = raw.strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,7}(\.[0-9]{1,2})?", price):
        raise ValueError("Ingresa un precio válido con hasta dos decimales.")
    whole, _, fraction = price.partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def stock_units(value):
    if not re.fullmatch(r"[0-9]{1,7}", value):
        raise ValueError("Ingresa una cantidad entera entre 0 y 9 999 999.")
    return int(value)


def form_rows(form, names):
    columns = [form.getlist(name) for name in names]
    if not any(columns):
        return []
    if len({len(column) for column in columns}) != 1 or len(columns[0]) > 20:
        raise ValueError("Revisa las filas. Puedes guardar hasta 20 por ficha.")
    return [dict(zip(names, (cell.strip() for cell in row))) for row in zip(*columns)]


def promotion_from_form(form):
    if form.get("promo_enabled") != "1":
        return []
    tiers = []
    rows = form_rows(form, ("promo_qty", "promo_total"))
    if not rows:
        rows = [{"promo_qty": form.get(f"promo_qty_{index}", "").strip(),
                 "promo_total": form.get(f"promo_total_{index}", "").strip()} for index in range(2)]
    for row in rows:
        quantity = row["promo_qty"]
        price = row["promo_total"]
        if not quantity and not price:
            continue
        if not re.fullmatch(r"[0-9]{1,3}", quantity) or int(quantity) < 2:
            raise ValueError("Usa cantidades de 2 a 999 unidades en la promoción.")
        total = price_in_cents(price)
        if total < 1:
            raise ValueError("El precio total de un pack debe ser mayor que cero.")
        tiers.append({"quantity": int(quantity), "total": total})
    if not tiers or len({tier["quantity"] for tier in tiers}) != len(tiers):
        raise ValueError("Completa al menos un pack y usa cantidades diferentes.")
    return sorted(tiers, key=lambda tier: tier["quantity"])


def prepare_image(upload):
    raw = upload.stream.read(IMAGE_LIMIT + 1)
    if len(raw) > IMAGE_LIMIT:
        raise ValueError("Cada foto puede pesar como máximo 8 MB.")
    try:
        with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as original:
            if original.width * original.height > Image.MAX_IMAGE_PIXELS:
                raise ValueError("Cada foto puede tener como máximo 36 megapíxeles.")
            picture = ImageOps.exif_transpose(original)
            picture.thumbnail((1600, 1600))
            rgba = picture.convert("RGBA")
            canvas = Image.new("RGB", picture.size, "white")
            canvas.paste(rgba, mask=rgba.getchannel("A"))
            output = io.BytesIO()
            canvas.save(output, "JPEG", quality=88, optimize=True)
            return (uuid4().hex, output.getvalue())
    except (OSError, Image.DecompressionBombError):
        raise ValueError("Selecciona fotos válidas en JPG, PNG o WebP.") from None


def variant_rows(form, base):
    rows = form_rows(form, ("variant_size", "variant_color", "variant_price", "variant_stock"))
    products = []
    keys = set()
    for row in rows:
        if not any(row.values()):
            continue
        size, color = row["variant_size"], row["variant_color"]
        key = (size.casefold(), color.casefold())
        if not (size or color) or len(size) > 50 or len(color) > 50 or key in keys:
            raise ValueError("Completa talla o color sin repetir la combinación.")
        keys.add(key)
        products.append({
            **base, "size": size, "color": color, "stock": stock_units(row["variant_stock"]),
            "price_cents": price_in_cents(row["variant_price"]) if row["variant_price"] else base["price_cents"],
        })
    return products


def description(values, sku, template, inputs, html):
    text = values["description"]
    if template:
        text = catalog.render_description(template, inputs, values, sku, app.config["CURRENCY"])
    elif html:
        text = catalog.HTML_CLEANER.clean(text)
    if len(text) > (20000 if html else 5000):
        raise ValueError("La descripción generada supera el tamaño permitido.")
    return text


def new_product(connection, values, template, inputs, html, operation=None):
    sku = "PK-" + secrets.token_hex(5).upper()
    while connection.execute("SELECT 1 FROM products WHERE sku = ?", (sku,)).fetchone():
        sku = "PK-" + secrets.token_hex(5).upper()
    values = {**values, "description": description(values, sku, template, inputs, html)}
    product_id = connection.execute(
        """INSERT INTO products (ref, sku, name, price_cents, stock, category, size, color, description)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [uuid4().hex, sku, *(values[key] for key in FIELDS)],
    ).lastrowid
    stock.record(connection, product_id, "initial", 0, values["stock"], "Stock al registrar",
                 session.get("username", "Administrador"), operation or uuid4().hex)
    return product_id


def add_photos(connection, product_id, photos, offset=0):
    connection.executemany(
        "INSERT INTO photos (photo_id, product_id, position, content) VALUES (?, ?, ?, ?)",
        [(photo_id, product_id, index, content) for index, (photo_id, content) in enumerate(photos, start=offset)],
    )


@app.route("/productos/nuevo", methods=["GET", "POST"])
@app.route("/productos/<int:product_id>", methods=["GET", "POST"])
def editor(product_id=None):
    current = product_or_404(product_id) if product_id is not None else None
    photos = photo_list(product_id)
    entries = catalog.groups(db())
    selected = catalog.selections(db(), product_id)
    template_id, template_inputs, promotion = catalog.product_options(db(), product_id)
    item = stock.metadata(db(), product_id)
    siblings = db().execute(
        """SELECT products.id, products.sku, products.size, products.color FROM products
           JOIN inventory_items ON inventory_items.product_id = products.id
           WHERE inventory_items.family = ? AND products.id <> ? ORDER BY products.id""",
        (item["family"], product_id),
    ).fetchall() if item["family"] else []
    view = {
        "product": current, "photos": photos, "entries": entries,
        "selected_categories": [str(row["id"]) for row in selected["category"]],
        "selected_tags": [str(row["id"]) for row in selected["tag"]],
        "selected_attributes": {row["id"]: row["value"] for row in selected["attribute"]},
        "template_id": template_id, "template_inputs": template_inputs,
        "promotion": promotion, "promo_enabled": bool(promotion),
        "item": item, "siblings": siblings,
        "operation": uuid4().hex,
    }
    if request.method == "GET":
        values = dict(current) if current else {"stock": 0}
        if current:
            values["price"] = money(current["price_cents"])
        return render_template("editor.html", values=values, **view)
    try:
        values = form_values()
        categories, tags, attributes = catalog.fields_from_form(entries, request.form)
        template, inputs = catalog.template_from_form(entries["template"], request.form)
        promotion = promotion_from_form(request.form)
        values["category"] = ", ".join(entry["name"] for entry in categories)
        variants = variant_rows(request.form, values) if current is None else []
        operation = request.form.get("create_operation", "")
        if not re.fullmatch(r"[a-f0-9]{32}", operation):
            operation = None
        description_html = bool(template["is_html"]) if template else request.form.get("description_html") == "1"
        location = request.form.get("location", "").strip()
        if len(location) > 120:
            raise ValueError("Usa hasta 120 caracteres para la ubicación.")
        minimum = stock_units(request.form.get("minimum", "").strip() or "0")
        cost = request.form.get("cost", "").strip()
        cost = price_in_cents(cost) if cost else None
        removed = set(request.form.getlist("remove"))
        kept = [photo["photo_id"] for photo in photos if photo["photo_id"] not in removed]
        cover = request.form.get("cover")
        if cover in kept:
            kept.remove(cover)
            kept.insert(0, cover)
        uploads = [upload for upload in request.files.getlist("photos") if upload.filename]
        if len(kept) + len(uploads) > MAX_PHOTOS:
            raise ValueError("Puedes guardar hasta 8 fotos por producto.")
        new_photos = [prepare_image(upload) for upload in uploads]
        if not catalog_lock.acquire(blocking=False):
            raise ValueError("Hay un envío en curso. Vuelve a guardar cuando termine.")
        try:
            with db() as connection:
                if current:
                    values["description"] = description(values, current["sku"], template, inputs, description_html)
                    parameters = [values[key] for key in FIELDS]
                    assignments = ", ".join(key + " = ?" for key in FIELDS)
                    changed = connection.execute(
                        f"""UPDATE products SET {assignments}, revision = revision + 1, sync_error = NULL
                            WHERE id = ? AND revision = ?""",
                        [*parameters, product_id, request.form.get("revision")],
                    )
                    if changed.rowcount != 1:
                        raise ValueError("La ficha cambió en otra ventana. Abre el producto de nuevo antes de guardar.")
                    connection.executemany("DELETE FROM photos WHERE product_id = ? AND photo_id = ?",
                                           [(product_id, photo_id) for photo_id in removed])
                    if current["stock"] != values["stock"]:
                        stock.record(connection, product_id, "adjustment", current["stock"], values["stock"],
                                     "Cambio en la ficha", session.get("username", "Administrador"), uuid4().hex)
                    connection.executemany("UPDATE photos SET position = ? WHERE photo_id = ?",
                                           list(enumerate(kept)))
                    add_photos(connection, product_id, new_photos, offset=len(kept))
                    catalog.save_product_details(connection, product_id, categories, tags, attributes,
                                                 template, inputs, promotion)
                    stock.save_metadata(connection, product_id, item["family"], location, minimum, cost, description_html)
                else:
                    if operation:
                        previous = connection.execute(
                            "SELECT product_id FROM stock_movements WHERE operation_id = ?", (operation,),
                        ).fetchone()
                        if previous:
                            return redirect(url_for("editor", product_id=previous["product_id"]))
                    family = uuid4().hex if variants else None
                    for index, fields in enumerate(variants or [values]):
                        created = new_product(connection, fields, template, inputs, description_html,
                                              operation if index == 0 else None)
                        catalog.save_product_details(connection, created, categories, tags, attributes,
                                                     template, inputs, promotion)
                        stock.save_metadata(connection, created, family, location, minimum, cost, description_html)
                        add_photos(connection, created, [(uuid4().hex, content) for _, content in new_photos])
                        if index == 0:
                            product_id = created
        finally:
            catalog_lock.release()
    except (ValueError, *database.INTEGRITY_ERRORS) as error:
        view.update(
            selected_categories=request.form.getlist("categories"), selected_tags=request.form.getlist("tags"),
            selected_attributes={entry["id"]: request.form.get(f"attribute_{entry['id']}")
                                 for entry in entries["attribute"]},
            template_id=request.form.get("template", type=int),
            template_inputs={key.removeprefix("template_"): value for key, value in request.form.items()
                             if key.startswith("template_")},
            promo_enabled=request.form.get("promo_enabled") == "1",
        )
        message = str(error) if isinstance(error, ValueError) else "La ficha o el catálogo cambió. Revisa los datos."
        return render_template("editor.html", values=request.form, submitted=True, revision=request.form.get("revision"),
                               error=message, **view), 400
    flash(f"{len(variants)} fichas registradas." if variants else "Producto guardado en el almacén.")
    return redirect(url_for("editor", product_id=product_id))


@app.post("/productos/<int:product_id>/duplicar")
def duplicate_product(product_id):
    with catalog_lock, db() as connection:
        original = product_or_404(product_id)
        operation = request.form.get("operation", "")
        operation = f"duplicate:{operation}" if re.fullmatch(r"[a-f0-9]{32}", operation) else None
        if operation:
            previous = connection.execute(
                "SELECT product_id FROM stock_movements WHERE operation_id = ?", (operation,),
            ).fetchone()
            if previous:
                return redirect(url_for("editor", product_id=previous["product_id"]))
        item = stock.metadata(connection, product_id)
        selected = catalog.selections(connection, product_id)
        template_id, inputs, promotion = catalog.product_options(connection, product_id)
        template = next((row for row in catalog.groups(connection)["template"] if row["id"] == template_id), None)
        values = {**dict(original), "name": original["name"][:142] + " (copia)", "stock": 0}
        try:
            duplicate = new_product(connection, values, template, inputs, item["description_html"], operation)
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("editor", product_id=product_id))
        catalog.save_product_details(
            connection, duplicate, selected["category"], selected["tag"],
            {row["id"]: row["value"] for row in selected["attribute"]}, template, inputs, promotion,
        )
        stock.save_metadata(connection, duplicate, None, item["location"], item["minimum"],
                            item["cost_cents"], item["description_html"])
        add_photos(connection, duplicate, [(uuid4().hex, row["content"]) for row in photo_list(product_id, True)])
    flash("Copia creada con un SKU nuevo y stock en cero.")
    return redirect(url_for("editor", product_id=duplicate))


@app.route("/movimientos")
def movements():
    product_id = request.args.get("producto", type=int)
    requested = product_or_404(product_id) if product_id is not None else None
    query = "WHERE stock_movements.product_id = ?" if requested else ""
    page = max(1, min(request.args.get("pagina", 1, type=int), 1000000))
    rows = db().execute(
        f"""SELECT stock_movements.*, products.name, products.sku FROM stock_movements
            JOIN products ON products.id = stock_movements.product_id {query}
            ORDER BY stock_movements.id DESC LIMIT 51 OFFSET ?""",
        [*([product_id] if requested else []), (page - 1) * 50],
    ).fetchall()
    state = db().execute("SELECT * FROM woo_stock_sync WHERE id = 1").fetchone()
    pending = db().execute(
        """SELECT woo_stock_lines.*, products.name, products.sku, products.stock
           FROM woo_stock_lines JOIN products ON products.id = woo_stock_lines.product_id
           WHERE state = 'pending' ORDER BY order_id LIMIT 30"""
    ).fetchall()
    return render_template("movements.html", rows=rows[:50], has_next=len(rows) > 50,
                           product=requested, kinds=stock.KINDS, state=state, pending=pending,
                           operation=uuid4().hex, page=page)


@app.post("/productos/<int:product_id>/movimiento")
def register_movement(product_id):
    target = url_for("movements", producto=product_id)
    try:
        kind = request.form.get("kind")
        quantity = stock_units(request.form.get("quantity", ""))
        note = request.form.get("note", "").strip()
        operation = request.form.get("operation", "")
        if kind not in {"entry", "sale", "return", "count"} or not re.fullmatch(r"[a-f0-9]{32}", operation):
            raise ValueError("Selecciona un tipo de movimiento válido.")
        if (quantity == 0 and kind != "count") or len(note) > 250:
            raise ValueError("Revisa la cantidad y el motivo del movimiento.")
        with catalog_lock, db() as connection:
            product = product_or_404(product_id)
            if connection.execute("SELECT id FROM stock_movements WHERE operation_id = ?", (operation,)).fetchone():
                return redirect(target)
            if kind == "count" and request.form.get("revision", type=int) != product["revision"]:
                raise ValueError("El stock cambió desde que abriste el conteo. Revisa la cantidad actual.")
            total = quantity if kind == "count" else product["stock"] + (-quantity if kind == "sale" else quantity)
            stock.change(connection, product, total, kind, note or stock.KINDS[kind],
                         session.get("username", "Administrador"), operation)
    except ValueError as error:
        flash(str(error), "error")
    else:
        orders_wakeup.set()
        flash("Movimiento guardado.")
    return redirect(target)


@app.post("/movimientos/woocommerce")
def order_settings():
    try:
        action = request.form.get("action")
        woo = Woo(app.config) if action != "pause" else None
        with catalog_lock, db() as connection:
            state = connection.execute("SELECT * FROM woo_stock_sync WHERE id = 1").fetchone()
            if woo and state and state["site"] != woo.base:
                raise WooError("La sincronización ya está asociada a otra tienda.")
            if action == "enable":
                if state:
                    connection.execute("UPDATE woo_stock_sync SET enabled = 1 WHERE id = 1")
                else:
                    now = stock.utc_stamp()
                    connection.execute("INSERT INTO woo_stock_sync VALUES (1, ?, ?, ?, NULL, 1)", (woo.base, now, now))
            elif action == "pause":
                connection.execute("UPDATE woo_stock_sync SET enabled = 0 WHERE id = 1")
            elif action != "sync" or not state or not state["enabled"]:
                abort(400)
        if action != "pause":
            orders_wakeup.set()
        flash("Sincronización pausada." if action == "pause" else "Consulta de pedidos programada.")
    except WooError as error:
        flash(str(error), "error")
    return redirect(url_for("movements"))


def reconcile_orders():
    state = db().execute("SELECT * FROM woo_stock_sync WHERE id = 1 AND enabled = 1").fetchone()
    if state is None:
        return
    try:
        woo = Woo(app.config)
        if woo.base != state["site"]:
            raise WooError("La URL de WooCommerce cambió desde que activaste los pedidos.")
        now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(seconds=5)
        upper = min(now, datetime.fromisoformat(state["checked_until"]) + timedelta(days=1)).isoformat()
        page, more = 1, upper > state["checked_until"]
        while more:
            orders, more = stock.fetch_page(woo, state, upper, page)
            with catalog_lock, db() as connection:
                if not connection.execute("SELECT id FROM woo_stock_sync WHERE id = 1 AND enabled = 1").fetchone():
                    return
                for order in orders:
                    stock.register_order(connection, order, state)
            page += 1
        pending = db().execute(
            """SELECT DISTINCT order_id FROM woo_stock_lines
               JOIN products ON products.id = woo_stock_lines.product_id
               WHERE state = 'pending' AND stock >= quantity ORDER BY order_id LIMIT 30"""
        ).fetchall()
        for row in pending:
            order = woo.request("GET", f"wc/v3/orders/{row['order_id']}", missing_ok=True,
                                params={"_fields": "id,status,date_paid_gmt,line_items"})
            with catalog_lock, db() as connection:
                if not connection.execute("SELECT id FROM woo_stock_sync WHERE id = 1 AND enabled = 1").fetchone():
                    return
                if order is None:
                    connection.execute("DELETE FROM woo_stock_lines WHERE order_id = ? AND state = 'pending'",
                                       (row["order_id"],))
                else:
                    stock.register_order(connection, order, state)
        with db() as connection:
            connection.execute("UPDATE woo_stock_sync SET checked_until = ?, last_error = NULL WHERE id = 1",
                               (max(upper, state["checked_until"]),))
    except (WooError, ValueError) as error:
        with db() as connection:
            connection.execute("UPDATE woo_stock_sync SET last_error = ? WHERE id = 1", (str(error),))


def run_order_cycle():
    if orders_lock.acquire(blocking=False):
        try:
            with app.app_context():
                reconcile_orders()
        finally:
            orders_lock.release()


def watch_orders():
    while True:
        orders_wakeup.clear()
        try:
            run_order_cycle()
        except (pymysql.Error, sqlite3.Error, ValueError, KeyError, TypeError):
            app.logger.exception("No se pudo conciliar el inventario de WooCommerce.")
        orders_wakeup.wait(timeout=60)


@app.template_filter()
def money(cents):
    cents = int(cents)
    absolute = abs(cents)
    return f"{'-' if cents < 0 else ''}{absolute // 100}.{absolute % 100:02d}"


@app.get("/fotos/<photo_id>.jpg")
def photo(photo_id):
    found = db().execute("SELECT content FROM photos WHERE photo_id = ?", (photo_id,)).fetchone()
    if found is None:
        abort(404)
    return send_file(io.BytesIO(found["content"]), mimetype="image/jpeg")


@app.post("/productos/<int:product_id>/enviar")
def sync(product_id):
    target = url_for("editor", product_id=product_id)
    if not catalog_lock.acquire(blocking=False):
        flash("Hay un envío o guardado en curso. Vuelve a intentarlo.", "error")
        return redirect(target)
    try:
        item = product_or_404(product_id)
        if str(item["revision"]) != request.form.get("revision"):
            flash("La ficha cambió. Revisa los datos guardados antes de enviar.", "error")
            return redirect(target)
        woo = Woo(app.config)
        if item["woo_site"] and item["woo_site"] != woo.base:
            raise WooError("Esta ficha ya está vinculada a otra URL de WooCommerce.")
        remote = woo.product(item)
        if not item["woo_site"]:
            with db() as connection:
                connection.execute("UPDATE products SET woo_site = ? WHERE id = ?", (woo.base, product_id))
        images = []
        for picture in photo_list(product_id, with_content=True):
            media_id = picture["woo_media_id"]
            if media_id is None or woo.request("GET", f"wp/v2/media/{media_id}", media=True, missing_ok=True) is None:
                media_id = woo.image(picture)
                with db() as connection:
                    connection.execute("UPDATE photos SET woo_media_id = ? WHERE photo_id = ?",
                                       (media_id, picture["photo_id"]))
            images.append({"id": media_id})
        attributes = [
            {"name": title, "options": [item[field]], "visible": True, "variation": False}
            for title, field in (("Talla", "size"), ("Color", "color")) if item[field]
        ]
        selected = catalog.selections(db(), product_id)
        attributes.extend(
            {"name": row["name"], "options": [row["value"]], "visible": True, "variation": False}
            for row in selected["attribute"]
        )
        payload = {
            "name": item["name"], "regular_price": money(item["price_cents"]),
            "description": (catalog.HTML_CLEANER.clean(item["description"])
                            if stock.metadata(db(), product_id)["description_html"]
                            else str(escape(item["description"])).replace("\n", "<br>")),
            "images": images, "attributes": attributes,
        }
        metadata = []
        if remote is None:
            metadata.append({"key": "sysalmacen_ref", "value": item["ref"]})
        for field, kind in (("categories", "category"), ("tags", "tag")):
            ids = [woo.term_id(field, row["name"]) for row in selected[kind]]
            key = f"sysalmacen_{field}"
            previous = next((entry["value"] for entry in (remote or {}).get("meta_data", [])
                             if entry.get("key") == key), [])
            if not isinstance(previous, list):
                previous = []
            if ids or previous:
                current_ids = [entry["id"] for entry in (remote or {}).get(field, [])]
                attached = list(dict.fromkeys([*ids, *(value for value in current_ids if value not in previous)]))
                payload[field] = [{"id": value} for value in attached]
                metadata.append({"key": key, "value": ids})
        if metadata:
            payload["meta_data"] = metadata
        if remote is None or request.form.get("send_stock") == "1":
            payload.update(manage_stock=True, stock_quantity=item["stock"])
        if remote is None:
            payload.update(sku=item["sku"], type="simple", status=woo.new_status)
            result = woo.request("POST", "wc/v3/products", json=payload)
        else:
            result = woo.request("PUT", f"wc/v3/products/{woo.id_from(remote)}", json=payload)
        with db() as connection:
            connection.execute(
                """UPDATE products SET woo_id = ?, synced_revision = revision, synced_at = ?, sync_error = NULL
                   WHERE id = ?""",
                (woo.id_from(result), datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), product_id),
            )
        if remote is None and woo.new_status == "draft":
            flash("Producto creado como borrador en WooCommerce.")
        else:
            flash("Producto enviado a WooCommerce.")
    except WooError as error:
        with db() as connection:
            connection.execute("UPDATE products SET sync_error = ? WHERE id = ?", (str(error), product_id))
        flash(str(error), "error")
    finally:
        catalog_lock.release()
    return redirect(target)


@app.cli.command("crear-admin")
@click.argument("username")
@click.password_option()
def create_admin(username, password):
    username = username.strip().casefold()
    if not username or len(username) > 120 or not 12 <= len(password) <= 256:
        raise click.ClickException("Usa un usuario válido y una contraseña de 12 a 256 caracteres.")
    try:
        with db() as connection:
            connection.execute("INSERT INTO admin VALUES (1, ?, ?)", (username, generate_password_hash(password)))
            if DB_DRIVER == "mysql" and not connection.execute("SELECT 1 FROM catalog_entries LIMIT 1").fetchone():
                catalog.seed_template(connection)
    except database.INTEGRITY_ERRORS:
        raise click.ClickException("La cuenta administradora ya existe.") from None
    click.echo(f"Cuenta creada: {username}")


@app.cli.command("probar-woo")
def check_woo():
    try:
        woo = Woo(app.config)
        woo.request("GET", "wc/v3/products", params={"per_page": 1, "context": "edit"})
        woo.request("GET", "wp/v2/media", media=True, params={"per_page": 1, "context": "edit"})
    except WooError as error:
        raise click.ClickException(str(error)) from None
    click.echo("WooCommerce y WordPress respondieron a las consultas autenticadas.")


@app.cli.command("actualizar-bd")
def upgrade_database():
    try:
        version = (database.mysql_schema(db()) if DB_DRIVER == "mysql"
                   else db().execute("PRAGMA user_version").fetchone()[0])
    except (pymysql.Error, ValueError) as error:
        raise click.ClickException(str(error)) from None
    click.echo(f"Base de datos de SYSAlmacen lista ({DB_DRIVER}). Esquema {version}.")


@app.cli.command("migrar-sqlite")
@click.argument("source", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def migrate_sqlite(source):
    if DB_DRIVER != "mysql":
        raise click.ClickException("Configura ALMACEN_DB_DRIVER=mysql antes de importar.")
    try:
        counts = database.import_sqlite(source, db())
    except (sqlite3.Error, pymysql.Error, ValueError) as error:
        raise click.ClickException(str(error)) from None
    for table, count in counts.items():
        click.echo(f"{table}: {count}")


@app.cli.command("respaldo")
@click.argument("target", type=click.Path(path_type=Path))
def backup(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("xb"):
            pass
    except FileExistsError:
        raise click.ClickException("El archivo de destino ya existe.") from None
    try:
        if DB_DRIVER == "mysql":
            database.backup_mysql(db(), target)
        else:
            with closing(database.sqlite_connection(target)) as destination:
                db().backup(destination)
    except (sqlite3.Error, pymysql.Error, ValueError, OSError) as error:
        target.unlink(missing_ok=True)
        raise click.ClickException(str(error)) from None
    click.echo(str(target.resolve()))


if __name__ == "__main__":
    from waitress import serve

    secure = app.config["SESSION_COOKIE_SECURE"]
    Thread(target=watch_orders, daemon=True, name="woocommerce-stock").start()
    serve(app, host="127.0.0.1", port=int(os.getenv("ALMACEN_PORT", "8002")),
          url_scheme="https" if secure else "http", threads=6,
          max_request_body_size=app.config["MAX_CONTENT_LENGTH"])
