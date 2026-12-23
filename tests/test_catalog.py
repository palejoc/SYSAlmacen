import io
import json
import os
import re
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests
from PIL import Image
from catalog import migrate
from database import sqlite_connection
from stock import register_order


class CatalogTest(unittest.TestCase):
    def test_migration_keeps_legacy_products_and_photos(self):
        root = Path(__file__).resolve().parents[1]
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.row_factory = sqlite3.Row
            connection.executescript((root / "schema.sql").read_text(encoding="utf-8"))
            connection.execute(
                """INSERT INTO products (id, ref, sku, name, price_cents, stock, category, size, color,
                   description, woo_id, synced_revision)
                   VALUES (1, 'ref', 'PK-1', 'Polo', 3000, 4, 'Ropa bebé', '', '', 'Detalle anterior', 21, 1)"""
            )
            connection.execute("INSERT INTO photos VALUES ('img', 1, 0, x'FFD8', NULL)")
            connection.commit()
            migrate(connection, root)
            migrate(connection, root)
            product = connection.execute("SELECT * FROM products").fetchone()
            self.assertEqual((product["sku"], product["description"], product["woo_id"]), ("PK-1", "Detalle anterior", 21))
            self.assertEqual(product["revision"], 2)
            self.assertEqual(connection.execute("SELECT content FROM photos").fetchone()[0], b"\xff\xd8")
            self.assertEqual(connection.execute("SELECT count(*) FROM product_catalog").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_upload_retry_and_stock_selection(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {
            "ALMACEN_SECRET_KEY": "a" * 40,
            "ALMACEN_DATA_DIR": directory,
            "ALMACEN_DB_DRIVER": "sqlite",
            "ALMACEN_HTTPS": "0",
            "ALMACEN_TRUSTED_HOSTS": "localhost",
            "WOO_URL": "https://tienda.example",
            "WOO_KEY": "wc-key",
            "WOO_SECRET": "wc-secret",
            "WP_USER": "wp-user",
            "WP_APP_PASSWORD": "wp-password",
            "WOO_NEW_STATUS": "draft",
        }):
            from app import app, run_order_cycle

            app.config["TESTING"] = True
            runner = app.test_cli_runner()
            self.assertEqual(runner.invoke(args=["crear-admin", "paul"],
                                           input="test-password-123\ntest-password-123\n").exit_code, 0)
            client = app.test_client()
            self.assertEqual(client.get("/").status_code, 302)
            login = client.get("/entrar")
            csrf = re.search(rb'name="csrf" value="([^"]+)"', login.data)[1].decode()
            self.assertEqual(client.post("/entrar", data={
                "csrf": csrf, "username": "paul", "password": "test-password-123",
            }).status_code, 302)
            with client.session_transaction() as session:
                csrf = session.setdefault("csrf", "test-token")
            self.assertEqual(client.post("/productos/nuevo", data={"name": "Polo"}).status_code, 400)
            for kind, name, detail in (
                ("category", "Ropa bebé", ""), ("tag", "Verano", ""),
                ("attribute", "Material", "Algodón\nLino"), ("template", "Polo", "{producto} de {material} · {sku}"),
            ):
                response = client.post(f"/catalogo/{kind}", data={"csrf": csrf, "name": name, "detail": detail})
                self.assertEqual(response.status_code, 302)
            data = {
                "csrf": csrf, "name": "Polo lavanda", "price": "34,90", "stock": "5", "size": "6",
                "categories": "2", "tags": "3", "attribute_4": "Algodón", "template": "5",
                "template_material": "algodón", "promo_enabled": "1",
                "promo_qty_0": "3", "promo_total_0": "70", "promo_qty_1": "6", "promo_total_1": "120",
            }
            photos = []
            for color in ("purple", "white"):
                picture = io.BytesIO()
                Image.new("RGB", (24, 24), color).save(picture, "PNG")
                picture.seek(0)
                photos.append((picture, color + ".png"))
            created = client.post("/productos/nuevo", data={**data, "photos": photos})
            self.assertEqual(created.status_code, 302)
            path = created.location
            editor = client.get(path)
            photo_ids = re.findall(rb'/fotos/([a-f0-9]+)\.jpg', editor.data)
            self.assertEqual(len(photo_ids), 2)
            self.assertRegex(editor.data, rb"PK-[0-9A-F]{10}")
            self.assertIn(b"Polo lavanda", client.get("/?q=lavanda").data)
            self.assertEqual(client.get(f"/fotos/{photo_ids[0].decode()}.jpg").mimetype, "image/jpeg")
            changed = client.post(path, data={**data, "revision": 1, "cover": photo_ids[1].decode()})
            self.assertEqual(changed.status_code, 302)
            self.assertEqual(client.post(path, data={**data, "revision": 1}).status_code, 400)

            media = {}
            terms = {}
            remote = {}
            writes = []

            def simulate(method, url, **kwargs):
                self.assertFalse(kwargs["allow_redirects"])
                route = url.split("/wp-json/", 1)[1]
                status = 200
                if route.startswith("wp/v2/media"):
                    self.assertEqual(kwargs["auth"], ("wp-user", "wp-password"))
                    if method == "POST":
                        key = kwargs["data"]["slug"]
                        self.assertTrue(kwargs["files"]["file"][1].startswith(b"\xff\xd8"))
                        media[key] = {"id": len(media) + 1}
                        answer = media[key]
                    elif route == "wp/v2/media":
                        key = kwargs["params"]["slug"]
                        answer = [media[key]] if key in media else []
                    else:
                        answer = {"id": int(route.rsplit("/", 1)[1])}
                elif route in {"wc/v3/products/categories", "wc/v3/products/tags"}:
                    self.assertEqual(kwargs["auth"], ("wc-key", "wc-secret"))
                    if method == "POST":
                        term = {**kwargs["json"], "id": len(terms) + 71}
                        terms[(route, term["slug"])] = term
                        answer = term
                    else:
                        key = (route, kwargs["params"]["slug"])
                        answer = [terms[key]] if key in terms else []
                else:
                    self.assertEqual(kwargs["auth"], ("wc-key", "wc-secret"))
                    if method == "POST":
                        writes.append(kwargs["json"])
                        remote.update(kwargs["json"], id=42)
                        raise requests.Timeout()
                    if method == "PUT":
                        payload = kwargs["json"]
                        writes.append(payload)
                        meta = {entry["key"]: entry for entry in remote["meta_data"]}
                        meta.update({entry["key"]: entry for entry in payload.get("meta_data", [])})
                        remote.update(payload, meta_data=list(meta.values()))
                        answer = remote
                    elif route == "wc/v3/products":
                        answer = [remote] if remote else []
                    else:
                        answer = remote
                response = Mock(status_code=status)
                response.json.return_value = answer
                return response

            with patch("woo.requests.request", side_effect=simulate):
                send = {"csrf": csrf, "revision": 2}
                client.post(path + "/enviar", data=send)
                self.assertIn(b"Error de env", client.get(path).data)
                client.post(path + "/enviar", data=send)
                self.assertIn(b"post=42", client.get(path).data)
                self.assertEqual(len(media), 2)
                self.assertEqual(len(terms), 2)
                self.assertEqual(writes[0]["status"], "draft")
                self.assertEqual(writes[0]["regular_price"], "34.90")
                self.assertEqual(writes[0]["stock_quantity"], 5)
                self.assertEqual(writes[0]["categories"], [{"id": 71}])
                self.assertEqual(writes[0]["tags"], [{"id": 72}])
                self.assertIn("Polo lavanda de algodón · PK-", writes[0]["description"])
                self.assertIn({"name": "Material", "options": ["Algodón"], "visible": True, "variation": False},
                              writes[0]["attributes"])
                self.assertEqual(list(media)[0], "sysalmacen-" + photo_ids[1].decode())
                self.assertNotIn("stock_quantity", writes[1])
                self.assertNotIn("status", writes[1])
                client.post(path + "/enviar", data={**send, "send_stock": "1"})
                self.assertEqual(writes[2]["stock_quantity"], 5)
                remote["categories"].append({"id": 91})
                client.post(path, data={**data, "revision": 2, "categories": ""})
                client.post(path + "/enviar", data={**send, "revision": 3})
                self.assertEqual(writes[3]["categories"], [{"id": 91}])

            backup = Path(directory) / "copia.sqlite3"
            self.assertEqual(runner.invoke(args=["respaldo", str(backup)]).exit_code, 0)
            with sqlite3.connect(backup) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM photos").fetchone()[0], 2)
                self.assertIn('"total": 12000', connection.execute("SELECT promotion FROM product_settings").fetchone()[0])
            connection.close()

            html = "<h2>{producto}</h2><img src='https://example.com/polo.jpg'><script>test</script>"
            self.assertEqual(client.post("/catalogo/template", data={
                "csrf": csrf, "editar": 5, "name": "Ficha polo", "detail": html, "html": "1",
            }).status_code, 302)
            variants = {
                "csrf": csrf, "name": "Conjunto", "price": "30", "stock": "0", "location": "Estante B",
                "minimum": "2", "cost": "15.50", "template": "5", "variant_size": ["8", "10"],
                "variant_color": ["Azul", "Azul"], "variant_price": ["", "32"], "variant_stock": ["2", "5"],
                "promo_enabled": "1", "promo_qty": ["2", "3", "6"], "promo_total": ["49", "70", "130"],
                "create_operation": "1" * 32,
            }
            result = client.post("/productos/nuevo", data=variants)
            self.assertEqual(result.status_code, 302)
            self.assertEqual(client.post("/productos/nuevo", data=variants).location, result.location)
            self.assertIn(b"Otras tallas", client.get(result.location).data)
            duplicate = client.post(result.location + "/duplicar", data={"csrf": csrf, "operation": "2" * 32})
            self.assertEqual(duplicate.status_code, 302)
            self.assertEqual(client.post(result.location + "/duplicar", data={
                "csrf": csrf, "operation": "2" * 32,
            }).location, duplicate.location)
            self.assertEqual(client.post("/catalogo/template?editar=1", data={
                "csrf": csrf, "editar": 5, "action": "delete",
            }).status_code, 302)
            with closing(sqlite_connection(Path(directory) / "almacen.sqlite3")) as connection:
                related = connection.execute(
                    "SELECT products.stock, products.description, inventory_items.cost_cents FROM products "
                    "JOIN inventory_items ON product_id = products.id WHERE family IS NOT NULL ORDER BY id",
                ).fetchall()
                self.assertEqual([row["stock"] for row in related], [2, 5])
                self.assertEqual(related[0]["cost_cents"], 1550)
                self.assertIn("<img", related[0]["description"])
                self.assertNotIn("script", related[0]["description"])
                self.assertIn(b"Conjunto", client.get("/productos?estado=reponer").data)
                self.assertEqual(len(json.loads(connection.execute(
                    "SELECT promotion FROM product_settings WHERE product_id = 2",
                ).fetchone()[0])), 3)
                self.assertIsNone(connection.execute(
                    "SELECT template_id FROM product_settings WHERE product_id = 2",
                ).fetchone()[0])
                self.assertEqual(connection.execute("SELECT stock FROM products WHERE id = 4").fetchone()[0], 0)
                sale = {"id": 12, "status": "processing", "date_paid_gmt": "2026-12-30T10:00:00",
                        "line_items": [{"id": 90, "product_id": 42, "quantity": 2}]}
                state = {"started_at": "2026-12-29T00:00:00", "site": "https://tienda.example"}
                with connection:
                    register_order(connection, sale, state)
                    register_order(connection, sale, state)
                row = connection.execute("SELECT id, stock, revision FROM products WHERE woo_id = 42").fetchone()
                self.assertEqual(row["stock"], 3)
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM stock_movements WHERE kind = 'woo_sale'"
                ).fetchone()[0], 1)
                form = {"csrf": csrf, "kind": "count", "quantity": "8",
                        "revision": row["revision"], "operation": "3" * 32}
                self.assertEqual(client.post(f"/productos/{row['id']}/movimiento", data=form).status_code, 302)
                self.assertIn(b"Conteo", client.get(f"/movimientos?producto={row['id']}").data)
                self.assertEqual(connection.execute("SELECT stock FROM products WHERE id = 1").fetchone()[0], 8)
                now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
                since = (now - timedelta(minutes=4)).isoformat()
                with patch("stock.utc_stamp", return_value=since):
                    self.assertEqual(client.post("/movimientos/woocommerce", data={
                        "csrf": csrf, "action": "enable",
                    }).status_code, 302)
                paid = (now - timedelta(minutes=2)).isoformat()
                automatic_order = {**sale, "id": 13, "date_paid_gmt": paid}
                with patch("woo.Woo.request", return_value=([automatic_order], {"X-WP-TotalPages": "1"})) as fetch:
                    run_order_cycle()
                self.assertTrue(fetch.called)
                self.assertEqual(connection.execute("SELECT stock FROM products WHERE id = 1").fetchone()[0], 6)
