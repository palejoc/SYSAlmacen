import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pymysql
from pymysql.cursors import DictCursor, SSDictCursor

import catalog

ROOT = Path(__file__).resolve().parent
SCHEMA_VERSION = 3
INTEGRITY_ERRORS = (sqlite3.IntegrityError, pymysql.IntegrityError)
LEGACY_TABLES = {
    "admin": ("id", "username", "password_hash"),
    "products": (
        "id", "ref", "sku", "name", "price_cents", "stock", "category", "size", "color", "description",
        "revision", "woo_site", "woo_id", "synced_revision", "synced_at", "sync_error",
    ),
    "photos": ("photo_id", "product_id", "position", "content", "woo_media_id"),
    "catalog_entries": ("id", "kind", "name", "key", "detail", "is_default"),
    "product_catalog": ("product_id", "entry_id", "value"),
    "product_settings": ("product_id", "template_id", "template_inputs", "promotion"),
}
TABLES = {
    **LEGACY_TABLES,
    "inventory_items": ("product_id", "family", "location", "minimum", "cost_cents", "description_html"),
    "stock_movements": ("id", "product_id", "kind", "quantity", "previous_stock", "new_stock",
                        "note", "actor", "created_at", "operation_id"),
    "template_markup": ("entry_id",),
    "woo_stock_sync": ("id", "site", "started_at", "checked_until", "last_error", "enabled"),
    "woo_stock_lines": ("order_id", "line_id", "product_id", "quantity", "state"),
}


def sqlite_connection(path, *, readonly=False):
    target = path.resolve().as_uri() + "?mode=ro" if readonly else path
    connection = sqlite3.connect(target, uri=readonly)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


class MySQLConnection:
    def __init__(self):
        password = os.getenv("ALMACEN_DB_PASSWORD", "")
        if not password:
            raise ValueError("Configura ALMACEN_DB_PASSWORD en .env para usar MySQL.")
        self.connection = pymysql.connect(
            host=os.getenv("ALMACEN_DB_HOST", "127.0.0.1"),
            port=int(os.getenv("ALMACEN_DB_PORT", "3306")),
            database=os.getenv("ALMACEN_DB_NAME", "sysalmacen"),
            user=os.getenv("ALMACEN_DB_USER", "sysalmacen_app"),
            password=password,
            charset="utf8mb4", binary_prefix=True, cursorclass=DictCursor, autocommit=True,
            connect_timeout=5, read_timeout=15, write_timeout=15,
        )

    def execute(self, sql, parameters=()):
        cursor = self.connection.cursor()
        cursor.execute(sql.replace("?", "%s"), parameters)
        return cursor

    def executemany(self, sql, rows):
        with self.connection.cursor() as cursor:
            cursor.executemany(sql.replace("?", "%s"), rows)

    def __enter__(self):
        self.connection.begin()
        return self

    def __exit__(self, error_type, error, traceback):
        if error_type is None:
            self.connection.commit()
        elif self.connection.open:
            self.connection.rollback()

    def close(self):
        if self.connection.open:
            self.connection.close()


def mysql_schema(connection, *, lock=False, allow_previous=False):
    sql = "SELECT version FROM almacen_schema WHERE id = 1"
    row = connection.execute(sql + (" FOR UPDATE" if lock else "")).fetchone()
    versions = {SCHEMA_VERSION, 2} if allow_previous else {SCHEMA_VERSION}
    if row is None or row["version"] not in versions:
        raise ValueError("El esquema MySQL de SYSAlmacen requiere mysql/003_inventario.sql.")
    return row["version"]


def copy_tables(reader, writer, tables=TABLES):
    counts = {}
    for table, columns in tables.items():
        names = ", ".join(f"`{column}`" for column in columns)
        parameters = ", ".join("?" for _ in columns)
        insert = f"INSERT INTO `{table}` ({names}) VALUES ({parameters})"
        count = 0
        reader.execute(f"SELECT {names} FROM `{table}`")
        for row in reader:
            writer.execute(insert, tuple(row[column] for column in columns))
            count += 1
        counts[table] = count
    return counts


def import_sqlite(source, destination):
    with TemporaryDirectory(prefix="sysalmacen-import-") as directory:
        with closing(sqlite_connection(source, readonly=True)) as original, closing(
            sqlite_connection(Path(directory) / "snapshot.sqlite3")
        ) as snapshot:
            existing = {row["name"] for row in original.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not {"admin", "products", "photos"}.issubset(existing):
                raise ValueError("El archivo no es una base SQLite de SYSAlmacen.")
            if original.execute("PRAGMA user_version").fetchone()[0] > SCHEMA_VERSION:
                raise ValueError("La base SQLite usa un esquema más reciente. Actualiza SYSAlmacen primero.")
            original.backup(snapshot)
            catalog.migrate(snapshot, ROOT)
            with destination:
                mysql_schema(destination, lock=True)
                for table in TABLES:
                    if destination.execute(f"SELECT 1 FROM `{table}` LIMIT 1").fetchone():
                        raise ValueError("El destino MySQL ya contiene datos. La importación requiere una base vacía.")
                with closing(snapshot.cursor()) as cursor:
                    return copy_tables(cursor, destination)


def backup_mysql(source, target):
    version = mysql_schema(source, allow_previous=True)
    with closing(sqlite_connection(target)) as destination:
        catalog.migrate(destination, ROOT)
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        source.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        try:
            with destination, source.connection.cursor(SSDictCursor) as cursor:
                destination.execute("DELETE FROM catalog_entries")
                copy_tables(cursor, destination, LEGACY_TABLES if version == 2 else TABLES)
        finally:
            if source.connection.open:
                source.connection.rollback()
