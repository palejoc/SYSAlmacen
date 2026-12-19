CREATE TABLE IF NOT EXISTS catalog_entries (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('category', 'tag', 'attribute', 'template')),
    name TEXT NOT NULL,
    key TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    is_default INTEGER NOT NULL DEFAULT 0,
    UNIQUE (kind, key)
);

CREATE UNIQUE INDEX IF NOT EXISTS catalog_default_template
ON catalog_entries (is_default) WHERE kind = 'template' AND is_default = 1;

CREATE TABLE IF NOT EXISTS product_catalog (
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    entry_id INTEGER NOT NULL REFERENCES catalog_entries(id),
    value TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (product_id, entry_id)
);

CREATE TABLE IF NOT EXISTS product_settings (
    product_id INTEGER PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
    template_id INTEGER REFERENCES catalog_entries(id),
    template_inputs TEXT NOT NULL DEFAULT '{}',
    promotion TEXT NOT NULL DEFAULT '[]'
);
