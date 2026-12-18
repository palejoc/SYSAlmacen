import io
import os
import re
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests
from PIL import Image


class CatalogTest(unittest.TestCase):
    def test_upload_retry_and_stock_selection(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {
            "ALMACEN_SECRET_KEY": "a" * 40,
            "ALMACEN_DATA_DIR": directory,
            "ALMACEN_HTTPS": "0",
            "ALMACEN_TRUSTED_HOSTS": "localhost",
            "WOO_URL": "https://tienda.example",
            "WOO_KEY": "wc-key",
            "WOO_SECRET": "wc-secret",
            "WP_USER": "wp-user",
            "WP_APP_PASSWORD": "wp-password",
            "WOO_NEW_STATUS": "draft",
        }):
            from app import app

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
            data = {"csrf": csrf, "name": "Polo lavanda", "price": "34,90", "stock": "5", "size": "6"}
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
                else:
                    self.assertEqual(kwargs["auth"], ("wc-key", "wc-secret"))
                    if method == "POST":
                        writes.append(kwargs["json"])
                        remote.update(kwargs["json"], id=42)
                        raise requests.Timeout()
                    if method == "PUT":
                        writes.append(kwargs["json"])
                        remote.update(kwargs["json"])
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
                self.assertIn(b"Producto #42", client.get(path).data)
                self.assertEqual(len(media), 2)
                self.assertEqual(writes[0]["status"], "draft")
                self.assertEqual(writes[0]["regular_price"], "34.90")
                self.assertEqual(writes[0]["stock_quantity"], 5)
                self.assertEqual(list(media)[0], "sysalmacen-" + photo_ids[1].decode())
                self.assertNotIn("stock_quantity", writes[1])
                self.assertNotIn("status", writes[1])
                client.post(path + "/enviar", data={**send, "send_stock": "1"})
                self.assertEqual(writes[2]["stock_quantity"], 5)

            backup = Path(directory) / "copia.sqlite3"
            self.assertEqual(runner.invoke(args=["respaldo", str(backup)]).exit_code, 0)
            with sqlite3.connect(backup) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM photos").fetchone()[0], 2)
            connection.close()
