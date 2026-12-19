import json
import re
import unicodedata
from pathlib import Path

KINDS = {
    "category": ("Categorías", "Categoría", "collection"),
    "attribute": ("Atributos", "Atributo", "sliders"),
    "tag": ("Etiquetas", "Etiqueta", "tag"),
    "template": ("Plantillas", "Plantilla", "file-text"),
}
VARIABLE = re.compile(r"\{([a-z][a-z0-9_]{0,29})\}")
AUTOMATIC = ("producto", "talla", "color", "categoria", "sku", "precio")


def entry_key(name):
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def migrate(connection, root: Path):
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
        connection.execute(
            """INSERT INTO catalog_entries (kind, name, key, detail, is_default)
               VALUES ('template', 'Descripción de ropa', 'descripción de ropa', ?, 1)""",
            ("Descubre {producto} de Pimienta Kids.\n\n{detalle}\n{cuidados}",),
        )
        connection.execute("PRAGMA user_version = 2")


def groups(connection):
    result = {kind: [] for kind in KINDS}
    for row in connection.execute("SELECT * FROM catalog_entries ORDER BY name COLLATE NOCASE"):
        entry = dict(row)
        if entry["kind"] == "template":
            entry["variables"] = custom_variables(entry["detail"])
        result[entry["kind"]].append(entry)
    return result


def custom_variables(template):
    return list(dict.fromkeys(key for key in VARIABLE.findall(template) if key not in AUTOMATIC))


def attribute_options(text):
    return list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))


def save_entry(connection, kind, form):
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
    if kind == "template":
        remaining = VARIABLE.sub("", detail)
        if not detail or len(detail) > 3000 or len(custom_variables(detail)) > 10:
            raise ValueError("Usa un texto de hasta 3000 caracteres y un máximo de 10 campos propios.")
        if "{" in remaining or "}" in remaining:
            raise ValueError("Usa variables como {producto} o {material}, en minúsculas y sin espacios.")
    is_default = kind == "template" and form.get("default") == "1"
    with connection:
        if is_default:
            connection.execute("UPDATE catalog_entries SET is_default = 0 WHERE kind = 'template'")
        connection.execute(
            "INSERT INTO catalog_entries (kind, name, key, detail, is_default) VALUES (?, ?, ?, ?, ?)",
            (kind, name, entry_key(name), detail, is_default),
        )


def selections(connection, product_id):
    rows = connection.execute(
        """SELECT catalog_entries.*, product_catalog.value FROM product_catalog
           JOIN catalog_entries ON catalog_entries.id = product_catalog.entry_id
           WHERE product_id = ? ORDER BY catalog_entries.name COLLATE NOCASE""", (product_id,),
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
    return VARIABLE.sub(lambda match: variables.get(match[1], ""), template["detail"]).strip()


def save_product_details(connection, product_id, categories, tags, attributes, template, inputs, promotion):
    connection.execute("DELETE FROM product_catalog WHERE product_id = ?", (product_id,))
    rows = [(product_id, item["id"], "") for item in categories + tags]
    rows.extend((product_id, entry_id, value) for entry_id, value in attributes.items())
    connection.executemany("INSERT INTO product_catalog VALUES (?, ?, ?)", rows)
    connection.execute(
        """INSERT INTO product_settings VALUES (?, ?, ?, ?)
           ON CONFLICT(product_id) DO UPDATE SET template_id = excluded.template_id,
               template_inputs = excluded.template_inputs, promotion = excluded.promotion""",
        (product_id, template["id"] if template else None, json.dumps(inputs), json.dumps(promotion)),
    )
