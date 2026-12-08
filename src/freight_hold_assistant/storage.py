"""Bootstrap the application-owned SQLite database."""

import sqlite3
from contextlib import closing
from pathlib import Path


def initialize_database(root: Path) -> None:
    database = root.resolve() / "instance" / "application.sqlite3"
    if database.resolve() != database:
        raise OSError("The application database path is redirected.")
    database.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            connection.execute("CREATE TABLE app_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.execute(
                "INSERT INTO app_metadata (key, value) VALUES (?, ?)",
                ("application", "freight-hold-assistant"),
            )
            connection.execute("PRAGMA user_version = 1")
        elif version != 1:
            raise sqlite3.DatabaseError("Unsupported application schema version.")
