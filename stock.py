from datetime import datetime, timedelta, timezone

from woo import WooError

MAX_STOCK = 9999999
KINDS = {
    "initial": "Alta de producto", "entry": "Entrada", "sale": "Salida / venta",
    "return": "Devolución", "count": "Conteo físico", "adjustment": "Ajuste de ficha",
    "woo_sale": "Venta WooCommerce",
}


def utc_stamp():
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()


def metadata(connection, product_id):
    row = connection.execute("SELECT * FROM inventory_items WHERE product_id = ?", (product_id,)).fetchone()
    return dict(row) if row else {"family": None, "location": "", "minimum": 0, "cost_cents": None, "description_html": 0}


def save_metadata(connection, product_id, family, location, minimum, cost_cents, description_html):
    connection.execute("DELETE FROM inventory_items WHERE product_id = ?", (product_id,))
    connection.execute("INSERT INTO inventory_items VALUES (?, ?, ?, ?, ?, ?)",
                       (product_id, family, location, minimum, cost_cents, int(description_html)))


def record(connection, product_id, kind, previous, total, note, actor, operation):
    connection.execute(
        """INSERT INTO stock_movements
           (product_id, kind, quantity, previous_stock, new_stock, note, actor, created_at, operation_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (product_id, kind, total - previous, previous, total, note, actor, utc_stamp(), operation),
    )


def change(connection, product, total, kind, note, actor, operation):
    if not 0 <= total <= MAX_STOCK:
        raise ValueError("El movimiento dejaría el stock fuera del rango permitido.")
    query = """UPDATE products SET stock = ?, revision = revision + 1
               WHERE id = ? AND revision = ?"""
    if kind == "woo_sale":
        query = """UPDATE products SET synced_revision = CASE WHEN synced_revision = revision
                   THEN revision + 1 ELSE synced_revision END,
                   stock = ?, revision = revision + 1 WHERE id = ? AND revision = ?"""
    changed = connection.execute(query, (total, product["id"], product["revision"]))
    if changed.rowcount != 1:
        raise ValueError("El stock cambió. Actualiza la página antes de intentarlo otra vez.")
    record(connection, product["id"], kind, product["stock"], total, note, actor, operation)


def fetch_page(woo, state, upper, page):
    start = (datetime.fromisoformat(state["checked_until"]) - timedelta(minutes=5)).isoformat()
    orders, headers = woo.request("GET", "wc/v3/orders", with_headers=True, params={
        "modified_after": start, "modified_before": upper, "dates_are_gmt": "true",
        "orderby": "modified", "order": "asc", "per_page": 50, "page": page,
        "_fields": "id,status,date_paid_gmt,line_items",
    })
    if not isinstance(orders, list):
        raise WooError("WooCommerce devolvió una lista de pedidos inesperada.")
    total = headers.get("X-WP-TotalPages", "")
    return orders, (page < int(total) if total.isdecimal() else len(orders) == 50)


def register_order(connection, order, state):
    order_id = order["id"]
    eligible = order.get("status") in {"processing", "completed"} and (
        (order.get("date_paid_gmt") or "") >= state["started_at"]
    )
    if not eligible:
        connection.execute(
            "DELETE FROM woo_stock_lines WHERE order_id = ? AND state = 'pending'", (order_id,),
        )
        return
    lines = connection.execute(
        "SELECT line_id, state FROM woo_stock_lines WHERE order_id = ?", (order_id,),
    ).fetchall()
    existing = {line["line_id"]: line["state"] for line in lines}
    retained = set()
    for line in order.get("line_items", []):
        line_id = line["id"]
        if existing.get(line_id) == "applied":
            continue
        remote_id = line.get("variation_id") or line.get("product_id")
        quantity = line.get("quantity")
        if (type(remote_id) is not int or remote_id < 1 or type(quantity) is not int
                or not 0 < quantity <= MAX_STOCK):
            continue
        product = connection.execute(
            "SELECT * FROM products WHERE woo_id = ? AND woo_site = ?", (remote_id, state["site"]),
        ).fetchone()
        if not product:
            continue
        retained.add(line_id)
        if line_id in existing:
            connection.execute("DELETE FROM woo_stock_lines WHERE order_id = ? AND line_id = ?",
                               (order_id, line_id))
        status = "pending"
        if product["stock"] >= quantity:
            change(connection, product, product["stock"] - quantity, "woo_sale", f"Pedido WooCommerce #{order_id}",
                   "WooCommerce", f"woo:{order_id}:{line_id}")
            status = "applied"
        connection.execute("INSERT INTO woo_stock_lines VALUES (?, ?, ?, ?, ?)",
                           (order_id, line_id, product["id"], quantity, status))
    connection.executemany(
        "DELETE FROM woo_stock_lines WHERE order_id = ? AND line_id = ? AND state = 'pending'",
        [(order_id, line_id) for line_id in existing.keys() - retained],
    )
