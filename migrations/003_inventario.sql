CREATE TABLE IF NOT EXISTS inventory_items (
    product_id INTEGER PRIMARY KEY,
    family VARCHAR(32),
    location VARCHAR(120) NOT NULL,
    minimum BIGINT NOT NULL CHECK (minimum >= 0),
    cost_cents BIGINT CHECK (cost_cents >= 0),
    description_html INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY,
    product_id BIGINT NOT NULL,
    kind VARCHAR(24) NOT NULL,
    quantity BIGINT NOT NULL,
    previous_stock BIGINT NOT NULL,
    new_stock BIGINT NOT NULL,
    note VARCHAR(250) NOT NULL,
    actor VARCHAR(120) NOT NULL,
    created_at VARCHAR(25) NOT NULL,
    operation_id VARCHAR(64) NOT NULL UNIQUE,
    FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE TABLE IF NOT EXISTS template_markup (
    entry_id INTEGER PRIMARY KEY,
    FOREIGN KEY (entry_id) REFERENCES catalog_entries(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS woo_stock_sync (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    site TEXT NOT NULL,
    started_at VARCHAR(25) NOT NULL,
    checked_until VARCHAR(25) NOT NULL,
    last_error TEXT,
    enabled INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS woo_stock_lines (
    order_id BIGINT NOT NULL,
    line_id BIGINT NOT NULL,
    product_id BIGINT NOT NULL,
    quantity BIGINT NOT NULL,
    state VARCHAR(12) NOT NULL,
    PRIMARY KEY (order_id, line_id),
    FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE INDEX IF NOT EXISTS inventory_family_idx ON inventory_items (family);
CREATE INDEX IF NOT EXISTS movement_product_idx ON stock_movements (product_id, id);
CREATE INDEX IF NOT EXISTS woo_line_state_idx ON woo_stock_lines (state, order_id);
