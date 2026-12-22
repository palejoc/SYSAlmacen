import io
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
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
    MAX_FORM_PARTS=40,
    CURRENCY=os.getenv("ALMACEN_CURRENCY", "PEN"),
    WOO_NEW_STATUS=os.getenv("WOO_NEW_STATUS", "draft"),
    **{name: os.getenv(name, "") for name in ("WOO_URL", "WOO_KEY", "WOO_SECRET", "WP_USER", "WP_APP_PASSWORD")},
)
catalog_lock = Lock()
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
        "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; "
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
        """SELECT products.*, (SELECT photo_id FROM photos WHERE product_id = products.id
           ORDER BY position LIMIT 1) AS cover FROM products ORDER BY id DESC LIMIT 7"""
    ).fetchall()
    gallery = db().execute(
        """SELECT p.id, p.name, p.price_cents,
           (SELECT photo_id FROM photos WHERE product_id = p.id ORDER BY position LIMIT 1) AS cover
           FROM products p WHERE EXISTS (SELECT 1 FROM photos WHERE product_id = p.id)
           ORDER BY p.id DESC LIMIT 4"""
    ).fetchall()
    return render_template("dashboard.html", summary=summary, recent=recent, gallery=gallery)


def inventory_summary():
    return db().execute(
        """SELECT count(*) AS products, coalesce(sum(stock), 0) AS units,
           count(CASE WHEN synced_revision = revision AND sync_error IS NULL THEN 1 END) AS synced,
           count(CASE WHEN stock = 0 THEN 1 END) AS out_of_stock
           FROM products"""
    ).fetchone()


@app.get("/productos")
def inventory():
    query = request.args.get("q", "").strip()[:120]
    filter_by = request.args.get("estado", "")
    page = request.args.get("pagina", 1, type=int)
    terms = ["1 = 1"]
    args = []
    if query:
        fields = ("concat_ws(' ', name, sku, category, size, color)" if DB_DRIVER == "mysql"
                  else "name || ' ' || sku || ' ' || category || ' ' || size || ' ' || color")
        terms.append(f"instr(lower({fields}), lower(?)) > 0")
        args.append(query)
    if filter_by == "pendientes":
        terms.append("(synced_revision IS NULL OR synced_revision <> revision OR sync_error IS NOT NULL)")
    if filter_by == "sin-stock":
        terms.append("stock = 0")
    condition = " AND ".join(terms)
    total = db().execute(f"SELECT count(*) AS total FROM products WHERE {condition}", args).fetchone()["total"]
    pages = max(1, (total + 23) // 24)
    page = max(1, min(page, pages))
    products = db().execute(
        f"""SELECT products.*, (SELECT photo_id FROM photos WHERE product_id = products.id
             ORDER BY position LIMIT 1) AS cover FROM products WHERE {condition}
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
    if request.method == "POST":
        try:
            if kind == "template" and request.form.get("action") == "default":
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
                catalog.save_entry(db(), kind, request.form)
                flash(f"{catalog.KINDS[kind][1]} guardada." if kind != "attribute" else "Atributo guardado.")
            return redirect(url_for("catalog_entries", kind=kind))
        except database.INTEGRITY_ERRORS:
            error = "Ya existe un registro con ese nombre."
        except ValueError as exception:
            error = str(exception)
    return render_template("catalog.html", kind=kind, labels=catalog.KINDS[kind],
                           entries=catalog.groups(db())[kind], values=request.form, error=error)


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
    for field, limit in (("name", 150), ("category", 80), ("size", 50), ("color", 50), ("description", 5000)):
        if len(values[field]) > limit:
            raise ValueError(f"Un campo de texto supera el máximo de {limit} caracteres.")
    if not values["name"]:
        raise ValueError("Escribe el nombre del producto.")
    values["price_cents"] = price_in_cents(values["price"])
    if not re.fullmatch(r"[0-9]{1,7}", values["stock"]):
        raise ValueError("Ingresa una cantidad entera entre 0 y 9 999 999.")
    values["stock"] = int(values["stock"])
    return values


def price_in_cents(raw):
    price = raw.strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,7}(\.[0-9]{1,2})?", price):
        raise ValueError("Ingresa un precio válido con hasta dos decimales.")
    whole, _, fraction = price.partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def promotion_from_form(form):
    if form.get("promo_enabled") != "1":
        return []
    tiers = []
    for index in range(2):
        quantity = form.get(f"promo_qty_{index}", "").strip()
        price = form.get(f"promo_total_{index}", "").strip()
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


@app.route("/productos/nuevo", methods=["GET", "POST"])
@app.route("/productos/<int:product_id>", methods=["GET", "POST"])
def editor(product_id=None):
    current = product_or_404(product_id) if product_id is not None else None
    photos = photo_list(product_id)
    entries = catalog.groups(db())
    selected = catalog.selections(db(), product_id)
    template_id, template_inputs, promotion = catalog.product_options(db(), product_id)
    view = {
        "product": current, "photos": photos, "entries": entries,
        "selected_categories": [str(row["id"]) for row in selected["category"]],
        "selected_tags": [str(row["id"]) for row in selected["tag"]],
        "selected_attributes": {row["id"]: row["value"] for row in selected["attribute"]},
        "template_id": template_id, "template_inputs": template_inputs,
        "promotion": promotion, "promo_enabled": bool(promotion),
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
                sku = current["sku"] if current else "PK-" + secrets.token_hex(5).upper()
                while not current and connection.execute("SELECT 1 FROM products WHERE sku = ?", (sku,)).fetchone():
                    sku = "PK-" + secrets.token_hex(5).upper()
                if template:
                    values["description"] = catalog.render_description(template, inputs, values, sku, app.config["CURRENCY"])
                    if len(values["description"]) > 5000:
                        raise ValueError("La descripción generada supera los 5000 caracteres.")
                parameters = [values[key] for key in FIELDS]
                if current:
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
                else:
                    product_id = connection.execute(
                        """INSERT INTO products (ref, sku, name, price_cents, stock, category, size, color, description)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", [uuid4().hex, sku, *parameters],
                    ).lastrowid
                catalog.save_product_details(connection, product_id, categories, tags, attributes,
                                             template, inputs, promotion)
                connection.executemany("UPDATE photos SET position = ? WHERE photo_id = ?",
                                       list(enumerate(kept)))
                connection.executemany(
                    "INSERT INTO photos (photo_id, product_id, position, content) VALUES (?, ?, ?, ?)",
                    [(photo_id, product_id, index, content)
                     for index, (photo_id, content) in enumerate(new_photos, start=len(kept))],
                )
        finally:
            catalog_lock.release()
    except ValueError as error:
        view.update(
            selected_categories=request.form.getlist("categories"), selected_tags=request.form.getlist("tags"),
            selected_attributes={entry["id"]: request.form.get(f"attribute_{entry['id']}")
                                 for entry in entries["attribute"]},
            template_id=request.form.get("template", type=int),
            template_inputs={key.removeprefix("template_"): value for key, value in request.form.items()
                             if key.startswith("template_")},
            promo_enabled=request.form.get("promo_enabled") == "1",
        )
        return render_template("editor.html", values=request.form, submitted=True,
                               revision=request.form.get("revision"), error=str(error), **view), 400
    flash("Producto guardado en el almacén.")
    return redirect(url_for("editor", product_id=product_id))


@app.template_filter()
def money(cents):
    return f"{cents // 100}.{cents % 100:02d}"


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
            "description": str(escape(item["description"])).replace("\n", "<br>"),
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
    serve(app, host="127.0.0.1", port=int(os.getenv("ALMACEN_PORT", "8002")),
          url_scheme="https" if secure else "http", threads=6,
          max_request_body_size=app.config["MAX_CONTENT_LENGTH"])
