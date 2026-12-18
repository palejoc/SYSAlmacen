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
from dotenv import load_dotenv
from flask import (
    Flask, abort, flash, g, redirect, render_template, request,
    send_file, session, url_for,
)
from markupsafe import escape
from PIL import Image, ImageOps
from werkzeug.security import check_password_hash, generate_password_hash

from woo import Woo, WooError

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
SECRET_KEY = os.getenv("ALMACEN_SECRET_KEY", "")
if len(SECRET_KEY) < 32:
    raise RuntimeError("Configura ALMACEN_SECRET_KEY con al menos 32 caracteres en .env.")

DATA_DIR = ROOT / os.getenv("ALMACEN_DATA_DIR", "data")
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB = DATA_DIR / "almacen.sqlite3"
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
    connection = sqlite3.connect(DB)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


with closing(connect()) as connection:
    connection.execute("PRAGMA journal_mode = WAL")
    connection.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))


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
    db().execute("SELECT id FROM admin LIMIT 1").fetchone()
    return {"service": "sysalmacen", "status": "ok"}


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
    query = request.args.get("q", "").strip()[:120]
    filter_by = request.args.get("estado", "")
    page = request.args.get("pagina", 1, type=int)
    terms = ["1 = 1"]
    args = []
    if query:
        terms.append("instr(lower(name || ' ' || sku || ' ' || category || ' ' || size || ' ' || color), lower(?)) > 0")
        args.append(query)
    if filter_by == "pendientes":
        terms.append("(synced_revision IS NULL OR synced_revision <> revision OR sync_error IS NOT NULL)")
    if filter_by == "sin-stock":
        terms.append("stock = 0")
    condition = " AND ".join(terms)
    total = db().execute(f"SELECT count(*) FROM products WHERE {condition}", args).fetchone()[0]
    pages = max(1, (total + 23) // 24)
    page = max(1, min(page, pages))
    products = db().execute(
        f"""SELECT products.*, (SELECT photo_id FROM photos WHERE product_id = products.id
             ORDER BY position LIMIT 1) AS cover FROM products WHERE {condition}
             ORDER BY id DESC LIMIT 24 OFFSET ?""",
        [*args, (page - 1) * 24],
    ).fetchall()
    summary = db().execute(
        """SELECT count(*) AS products, coalesce(sum(stock), 0) AS units,
           count(CASE WHEN synced_revision = revision AND sync_error IS NULL THEN 1 END) AS synced
           FROM products"""
    ).fetchone()
    return render_template("index.html", products=products, summary=summary, total=total,
                           query=query, filter_by=filter_by, page=page, pages=pages)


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
    price = values["price"].replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,7}(\.[0-9]{1,2})?", price):
        raise ValueError("Ingresa un precio válido con hasta dos decimales.")
    if not re.fullmatch(r"[0-9]{1,7}", values["stock"]):
        raise ValueError("Ingresa una cantidad entera entre 0 y 9 999 999.")
    whole, _, fraction = price.partition(".")
    values["price_cents"] = int(whole) * 100 + int(fraction.ljust(2, "0"))
    values["stock"] = int(values["stock"])
    return values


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
    if request.method == "GET":
        values = dict(current) if current else {"stock": 0}
        if current:
            values["price"] = money(current["price_cents"])
        return render_template("editor.html", product=current, photos=photos, values=values)
    try:
        values = form_values()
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
        parameters = [values[key] for key in FIELDS]
        if not catalog_lock.acquire(blocking=False):
            raise ValueError("Hay un envío en curso. Vuelve a guardar cuando termine.")
        try:
            with db() as connection:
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
                    sku = "PK-" + secrets.token_hex(5).upper()
                    while connection.execute("SELECT 1 FROM products WHERE sku = ?", (sku,)).fetchone():
                        sku = "PK-" + secrets.token_hex(5).upper()
                    product_id = connection.execute(
                        """INSERT INTO products (ref, sku, name, price_cents, stock, category, size, color, description)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", [uuid4().hex, sku, *parameters],
                    ).lastrowid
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
        return render_template("editor.html", product=current, photos=photos, values=request.form,
                               revision=request.form.get("revision"), error=str(error)), 400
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
        payload = {
            "name": item["name"], "regular_price": money(item["price_cents"]),
            "description": str(escape(item["description"])).replace("\n", "<br>"),
            "images": images, "attributes": attributes,
        }
        if remote is None or request.form.get("send_stock") == "1":
            payload.update(manage_stock=True, stock_quantity=item["stock"])
        if remote is None:
            payload.update(sku=item["sku"], type="simple", status=woo.new_status,
                           meta_data=[{"key": "sysalmacen_ref", "value": item["ref"]}])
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
    except sqlite3.IntegrityError:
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
        with closing(sqlite3.connect(target)) as destination:
            db().backup(destination)
    except sqlite3.Error:
        target.unlink(missing_ok=True)
        raise
    click.echo(str(target.resolve()))


if __name__ == "__main__":
    from waitress import serve

    secure = app.config["SESSION_COOKIE_SECURE"]
    serve(app, host="127.0.0.1", port=int(os.getenv("ALMACEN_PORT", "8002")),
          url_scheme="https" if secure else "http", threads=6,
          max_request_body_size=app.config["MAX_CONTENT_LENGTH"])
