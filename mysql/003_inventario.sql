USE sysalmacen;

CREATE TABLE IF NOT EXISTS inventory_items (
    product_id BIGINT PRIMARY KEY,
    family VARCHAR(32),
    location VARCHAR(120) NOT NULL,
    minimum BIGINT NOT NULL CHECK (minimum >= 0),
    cost_cents BIGINT CHECK (cost_cents >= 0),
    description_html INTEGER NOT NULL DEFAULT 0,
    INDEX inventory_family_idx (family),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS stock_movements (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    product_id BIGINT NOT NULL,
    kind VARCHAR(24) NOT NULL,
    quantity BIGINT NOT NULL,
    previous_stock BIGINT NOT NULL,
    new_stock BIGINT NOT NULL,
    note VARCHAR(250) NOT NULL,
    actor VARCHAR(120) NOT NULL,
    created_at VARCHAR(25) NOT NULL,
    operation_id VARCHAR(64) NOT NULL UNIQUE,
    INDEX movement_product_idx (product_id, id),
    FOREIGN KEY (product_id) REFERENCES products(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS template_markup (
    entry_id BIGINT PRIMARY KEY,
    FOREIGN KEY (entry_id) REFERENCES catalog_entries(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS woo_stock_sync (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    site TEXT NOT NULL,
    started_at VARCHAR(25) NOT NULL,
    checked_until VARCHAR(25) NOT NULL,
    last_error TEXT,
    enabled INTEGER NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS woo_stock_lines (
    order_id BIGINT NOT NULL,
    line_id BIGINT NOT NULL,
    product_id BIGINT NOT NULL,
    quantity BIGINT NOT NULL,
    state VARCHAR(12) NOT NULL,
    PRIMARY KEY (order_id, line_id),
    INDEX woo_line_state_idx (state, order_id),
    FOREIGN KEY (product_id) REFERENCES products(id)
) ENGINE=InnoDB;

UPDATE almacen_schema SET version = 3 WHERE id = 1 AND version = 2;
