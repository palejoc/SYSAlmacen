CREATE DATABASE IF NOT EXISTS sysalmacen
    CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

USE sysalmacen;

CREATE TABLE IF NOT EXISTS almacen_schema (
    id TINYINT PRIMARY KEY CHECK (id = 1),
    version INT NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS admin (
    id TINYINT PRIMARY KEY CHECK (id = 1),
    username VARCHAR(120) NOT NULL,
    password_hash TEXT NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS products (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    ref VARCHAR(32) NOT NULL UNIQUE,
    sku VARCHAR(32) NOT NULL UNIQUE,
    name TEXT NOT NULL,
    price_cents BIGINT NOT NULL CHECK (price_cents >= 0),
    stock BIGINT NOT NULL CHECK (stock >= 0),
    category TEXT NOT NULL,
    size TEXT NOT NULL,
    color TEXT NOT NULL,
    description TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 1,
    woo_site TEXT,
    woo_id BIGINT,
    synced_revision BIGINT,
    synced_at TEXT,
    sync_error TEXT
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS photos (
    photo_id VARCHAR(32) PRIMARY KEY,
    product_id BIGINT NOT NULL,
    position INT NOT NULL,
    content LONGBLOB NOT NULL,
    woo_media_id BIGINT,
    INDEX photos_product_idx (product_id, position),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS catalog_entries (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    kind VARCHAR(12) NOT NULL CHECK (kind IN ('category', 'tag', 'attribute', 'template')),
    name TEXT NOT NULL,
    `key` TEXT NOT NULL,
    detail TEXT NOT NULL,
    is_default TINYINT NOT NULL DEFAULT 0,
    key_digest BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(`key`, 256))) STORED,
    default_template TINYINT GENERATED ALWAYS AS (
        CASE WHEN kind = 'template' AND is_default = 1 THEN 1 ELSE NULL END
    ) STORED,
    UNIQUE (kind, key_digest),
    UNIQUE (default_template)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS product_catalog (
    product_id BIGINT NOT NULL,
    entry_id BIGINT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (product_id, entry_id),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
    FOREIGN KEY (entry_id) REFERENCES catalog_entries(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS product_settings (
    product_id BIGINT PRIMARY KEY,
    template_id BIGINT,
    template_inputs TEXT NOT NULL,
    promotion TEXT NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
    FOREIGN KEY (template_id) REFERENCES catalog_entries(id)
) ENGINE=InnoDB;

INSERT IGNORE INTO almacen_schema (id, version) VALUES (1, 2);

CREATE USER IF NOT EXISTS 'sysalmacen_app'@'127.0.0.1' IDENTIFIED BY RANDOM PASSWORD;
GRANT SELECT, INSERT, UPDATE, DELETE ON sysalmacen.* TO 'sysalmacen_app'@'127.0.0.1';
