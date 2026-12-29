"""Shared SQLite schema-migration helpers."""

import sqlite3


def ensure_column(db: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """Add `column` to `table` if an older version of the database does not have it yet."""
    if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
