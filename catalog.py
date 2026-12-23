import json
import re
import unicodedata
from pathlib import Path
from html import escape

import nh3

KINDS = {
    "category": ("Categorías", "Categoría", "collection"),
    "attribute": ("Atributos", "Atributo", "sliders"),
    "tag": ("Etiquetas", "Etiqueta", "tag"),
    "template": ("Plantillas", "Plantilla", "file-text"),
}
VARIABLE = re.compile(r"\{([a-z][a-z0-9_]{0,29})\}")
AUTOMATIC = ("producto", "talla", "color", "categoria", "sku", "precio")
HTML_CLEANER = nh3.Cleaner(
    tags={"p", "br", "strong", "b", "em", "i", "u", "h2", "h3", "h4", "ul", "ol", "li",
          "blockquote", "div", "span", "a", "img", "video", "source"},
    clean_content_tags={"script", "style", "iframe", "object", "svg", "math"},
    attributes={"a": {"href", "title"}, "img": {"src", "alt", "title"},
                "video": {"src", "controls", "poster", "preload"}, "source": {"src", "type"}},
    set_tag_attribute_values={"video": {"controls": "", "preload": "none"}},
    url_schemes={"https"}, url_relative="deny",
)


def entry_key(name):
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def migrate(connection, root: Path):
    migrate_catalog(connection, root)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("PRAGMA user_version").fetchone()[0] < 3:
            for statement in (root / "migrations" / "003_inventario.sql").read_text(encoding="utf-8").split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute("PRAGMA user_version = 3")


def migrate_catalog(connection, root):
    connection.executescript((root / "schema.sql").read_text(encoding="utf-8"))
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("PRAGMA user_version").fetchone()[0] >= 2:
            return
        script = (root / "migrations" / "002_catalog.sql").read_text(encoding="utf-8")
        for statement in script.split(";"):
            if statement.strip():
                connection.execute(statement)
        for product in connection.execute("SELECT id, category FROM products WHERE trim(category) <> ''").fetchall():
            name = product["category"].strip()
            key = entry_key(name)
            connection.execute(
                "INSERT OR IGNORE INTO catalog_entries (kind, name, key) VALUES ('category', ?, ?)", (name, key),
            )
            connection.execute(
                """INSERT OR IGNORE INTO product_catalog (product_id, entry_id)
                   SELECT ?, id FROM catalog_entries WHERE kind = 'category' AND key = ?""", (product["id"], key),
            )
        connection.execute(
            """UPDATE products SET revision = revision + 1
               WHERE woo_id IS NOT NULL AND id IN (SELECT product_id FROM product_catalog)"""
        )
        seed_template(connection)
        connection.execute("PRAGMA user_version = 2")


def seed_template(connection):
    connection.execute(
        """INSERT INTO catalog_entries (kind, name, `key`, detail, is_default)
           VALUES ('template', 'Descripción de ropa', 'descripción de ropa', ?, 1)""",
        ("Descubre {producto} de Pimienta Kids.\n\n{detalle}\n{cuidados}",),
    )


def groups(connection):
    result = {kind: [] for kind in KINDS}
    for row in connection.execute(
        """SELECT catalog_entries.*, CASE WHEN template_markup.entry_id IS NULL THEN 0 ELSE 1 END AS is_html
           FROM catalog_entries LEFT JOIN template_markup ON template_markup.entry_id = catalog_entries.id
           ORDER BY LOWER(name), id"""
    ):
        entry = dict(row)
        if entry["kind"] == "template":
            entry["variables"] = custom_variables(entry["detail"])
        result[entry["kind"]].append(entry)
    return result


def custom_variables(template):
    return list(dict.fromkeys(key for key in VARIABLE.findall(template) if key not in AUTOMATIC))


def attribute_options(text):
    return list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))


def save_entry(connection, kind, form, entry_id=None):
    name = form.get("name", "").strip()
    if not name or len(name) > 80:
        raise ValueError("Escribe un nombre de hasta 80 caracteres.")
    detail = form.get("detail", "").strip()
    if kind not in {"template", "attribute"}:
        detail = ""
    if kind == "attribute":
        options = attribute_options(detail)
        if len(options) > 30 or any(len(option) > 80 for option in options):
            raise ValueError("Puedes guardar hasta 30 valores de 80 caracteres cada uno.")
        if entry_key(name) in ("talla", "color"):
            raise ValueError("Talla y color ya tienen sus propios campos en el producto.")
        detail = "\n".join(options)
    is_html = kind == "template" and form.get("html") == "1"
    if is_html:
        detail = HTML_CLEANER.clean(detail) if len(detail) <= 12000 else detail
    if kind == "template":
        remaining = VARIABLE.sub("", detail)
        if not detail or len(detail) > (12000 if is_html else 3000) or len(custom_variables(detail)) > 10:
            raise ValueError("Revisa la longitud de la plantilla. Puedes usar hasta 10 campos propios.")
        if "{" in remaining or "}" in remaining:
            raise ValueError("Usa variables como {producto} o {material}, en minúsculas y sin espacios.")
    is_default = kind == "template" and form.get("default") == "1"
    with connection:
        if is_default:
            connection.execute("UPDATE catalog_entries SET is_default = 0 WHERE kind = 'template'")
        if entry_id is None:
            entry_id = connection.execute(
                "INSERT INTO catalog_entries (kind, name, `key`, detail, is_default) VALUES (?, ?, ?, ?, ?)",
                (kind, name, entry_key(name), detail, is_default),
            ).lastrowid
        else:
            connection.execute(
                "UPDATE catalog_entries SET name = ?, `key` = ?, detail = ?, is_default = ? WHERE id = ? AND kind = ?",
                (name, entry_key(name), detail, is_default, entry_id, kind),
            )
        if kind == "template":
            connection.execute("DELETE FROM template_markup WHERE entry_id = ?", (entry_id,))
            if is_html:
                connection.execute("INSERT INTO template_markup VALUES (?)", (entry_id,))


def delete_template(connection, entry_id):
    with connection:
        connection.execute(
            "UPDATE product_settings SET template_id = NULL, template_inputs = '{}' WHERE template_id = ?", (entry_id,),
        )
        connection.execute("DELETE FROM catalog_entries WHERE kind = 'template' AND id = ?", (entry_id,))


def selections(connection, product_id):
    rows = connection.execute(
        """SELECT catalog_entries.*, product_catalog.value FROM product_catalog
           JOIN catalog_entries ON catalog_entries.id = product_catalog.entry_id
           WHERE product_id = ? ORDER BY LOWER(catalog_entries.name), catalog_entries.id""", (product_id,),
    ).fetchall()
    return {kind: [row for row in rows if row["kind"] == kind] for kind in ("category", "tag", "attribute")}


def product_options(connection, product_id):
    row = connection.execute("SELECT * FROM product_settings WHERE product_id = ?", (product_id,)).fetchone()
    if row:
        return row["template_id"], json.loads(row["template_inputs"]), json.loads(row["promotion"])
    if product_id is None:
        default = connection.execute(
            "SELECT id FROM catalog_entries WHERE kind = 'template' AND is_default = 1",
        ).fetchone()
        if default:
            return default["id"], {}, []
    return None, {}, []


def fields_from_form(entries, form):
    categories = [entry for entry in entries["category"] if str(entry["id"]) in form.getlist("categories")]
    tags = [entry for entry in entries["tag"] if str(entry["id"]) in form.getlist("tags")]
    if len(categories) > 8 or len(tags) > 12:
        raise ValueError("Selecciona hasta 8 categorías y 12 etiquetas por producto.")
    values = {}
    for entry in entries["attribute"]:
        value = form.get(f"attribute_{entry['id']}", "").strip()
        if not value:
            continue
        options = attribute_options(entry["detail"])
        if len(value) > 80 or (options and value not in options):
            raise ValueError(f"Revisa el valor de {entry['name']}.")
        values[entry["id"]] = value
    if len(values) > 12:
        raise ValueError("Selecciona hasta 12 atributos por producto.")
    return categories, tags, values


def template_from_form(entries, form):
    template = next((entry for entry in entries if str(entry["id"]) == form.get("template")), None)
    inputs = {key: form.get(f"template_{key}", "").strip() for key in template["variables"]} if template else {}
    if any(len(value) > 500 for value in inputs.values()):
        raise ValueError("Cada campo de la plantilla puede tener hasta 500 caracteres.")
    return template, inputs


def render_description(template, inputs, values, sku, currency):
    cents = values["price_cents"]
    variables = {
        **inputs, "producto": values["name"], "sku": sku,
        "talla": values["size"], "color": values["color"], "categoria": values["category"],
        "precio": f"{currency} {cents // 100}.{cents % 100:02d}",
    }
    if template["is_html"]:
        filled = VARIABLE.sub(lambda match: escape(variables.get(match[1], ""), quote=True), template["detail"])
        return HTML_CLEANER.clean(filled).strip()
    return VARIABLE.sub(lambda match: variables.get(match[1], ""), template["detail"]).strip()


def save_product_details(connection, product_id, categories, tags, attributes, template, inputs, promotion):
    connection.execute("DELETE FROM product_catalog WHERE product_id = ?", (product_id,))
    rows = [(product_id, item["id"], "") for item in categories + tags]
    rows.extend((product_id, entry_id, value) for entry_id, value in attributes.items())
    connection.executemany("INSERT INTO product_catalog VALUES (?, ?, ?)", rows)
    connection.execute("DELETE FROM product_settings WHERE product_id = ?", (product_id,))
    connection.execute(
        "INSERT INTO product_settings VALUES (?, ?, ?, ?)",
        (product_id, template["id"] if template else None, json.dumps(inputs), json.dumps(promotion)),
    )
