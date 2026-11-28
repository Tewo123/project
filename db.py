import sqlite3
from pathlib import Path

from flask import current_app


def connect_db(database_path: str | Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with foreign-key enforcement enabled."""
    if database_path is None:
        database_path = current_app.config["DATABASE_PATH"]

    connection = sqlite3.connect(str(database_path))
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(database_path: str | Path, schema_path: str | Path) -> None:
    """Create missing schema objects without replacing an existing database."""
    database_file = Path(database_path).expanduser().resolve()
    schema_file = Path(schema_path).expanduser().resolve()
    database_file.parent.mkdir(parents=True, exist_ok=True)

    connection = connect_db(database_file)
    try:
        connection.executescript(schema_file.read_text(encoding="utf-8"))
        connection.commit()
    finally:
        connection.close()
