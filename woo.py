import re
import unicodedata
from hashlib import sha256
from html import unescape
from urllib.parse import urlsplit

import requests
from catalog import entry_key


class WooError(Exception):
    pass


class Woo:
    def __init__(self, config):
        self.base = config["WOO_URL"].rstrip("/")
        self.woo_auth = (config["WOO_KEY"], config["WOO_SECRET"])
        self.wp_auth = (config["WP_USER"], config["WP_APP_PASSWORD"])
        self.new_status = config["WOO_NEW_STATUS"]
        try:
            url = urlsplit(self.base)
            valid = (url.scheme == "https" and url.hostname and not url.username
                     and not url.password and not url.fragment and not url.query)
        except ValueError:
            valid = False
        if not valid or not all(self.woo_auth + self.wp_auth):
            raise WooError("Completa la URL HTTPS y las credenciales de WooCommerce y WordPress en .env.")
        if self.new_status not in {"draft", "publish"}:
            raise WooError("WOO_NEW_STATUS debe ser draft o publish.")

    def request(self, method, path, *, media=False, missing_ok=False, with_headers=False, **kwargs):
        try:
            response = requests.request(
                method, self.base + "/wp-json/" + path,
                auth=self.wp_auth if media else self.woo_auth,
                timeout=(5, 12), allow_redirects=False, **kwargs,
            )
        except requests.RequestException:
            raise WooError("La tienda no respondió. Puedes volver a intentar la sincronización.") from None
        if response.status_code == 404 and missing_ok:
            return None
        try:
            result = response.json()
        except ValueError:
            result = None
        if 200 <= response.status_code < 300 and isinstance(result, (list, dict)):
            return (result, response.headers) if with_headers else result
        code = result.get("code", "") if isinstance(result, dict) else ""
        safe_code = "".join(char for char in str(code) if char.isalnum() or char == "_")[:80]
        detail = f" · {safe_code}" if safe_code else ""
        service = "WordPress (fotos)" if media else "WooCommerce"
        raise WooError(f"{service} devolvió HTTP {response.status_code}{detail}.")

    def product(self, item):
        if item["woo_id"]:
            remote = self.request("GET", f"wc/v3/products/{item['woo_id']}", missing_ok=True)
        else:
            remote = None
        if remote is None:
            matches = self.request("GET", "wc/v3/products", params={"sku": item["sku"], "status": "any"})
            if not isinstance(matches, list) or len(matches) > 1:
                raise WooError("La búsqueda del SKU en WooCommerce devolvió un resultado inesperado.")
            remote = matches[0] if matches else None
        if remote is not None:
            owned = any(
                meta.get("key") == "sysalmacen_ref" and meta.get("value") == item["ref"]
                for meta in remote.get("meta_data", [])
            )
            if not owned or remote.get("sku") != item["sku"] or remote.get("type") != "simple":
                raise WooError("El SKU o ID está vinculado a otro producto en WooCommerce. Revisa la ficha remota.")
        return remote

    def image(self, item):
        slug = "sysalmacen-" + item["photo_id"]
        matches = self.request("GET", "wp/v2/media", media=True, params={"slug": slug, "context": "edit"})
        if not isinstance(matches, list):
            raise WooError("WordPress devolvió una respuesta inesperada al buscar la foto.")
        if matches:
            return self.id_from(matches[0])
        result = self.request(
            "POST", "wp/v2/media", media=True,
            files={"file": (slug + ".jpg", item["content"], "image/jpeg")},
            data={"slug": slug},
        )
        return self.id_from(result)

    def term_id(self, kind, name):
        text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
        slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
        if not slug:
            slug = "sysalmacen-" + sha256(entry_key(name).encode()).hexdigest()[:16]
        path = f"wc/v3/products/{kind}"
        matches = self.request("GET", path, params={"slug": slug})
        if not isinstance(matches, list) or len(matches) > 1:
            raise WooError("WooCommerce devolvió un resultado inesperado al buscar una categoría o etiqueta.")
        if matches:
            if entry_key(unescape(matches[0].get("name", ""))) != entry_key(name):
                raise WooError(f"El identificador «{slug}» ya pertenece a otro nombre en WooCommerce.")
            return self.id_from(matches[0])
        return self.id_from(self.request("POST", path, json={"name": name, "slug": slug}))

    @staticmethod
    def id_from(result):
        if not isinstance(result, dict) or type(result.get("id")) is not int or result["id"] < 1:
            raise WooError("La tienda devolvió una respuesta sin un ID válido.")
        return result["id"]
