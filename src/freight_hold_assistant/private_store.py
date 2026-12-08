"""Local ingestion snapshots, masked run counts, and retention transactions."""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

TABLES = {"private": "evidence", "index": "search_index", "vault": "vault", "log": "run_log"}
APPLICATION_ID = 0x46484132


def validate_state_dir(directory: Path, blocked: tuple[Path, ...]) -> None:
    sync_paths = [Path(value).resolve() for name in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")
                  if (value := os.environ.get(name))]
    if (any(part.casefold().startswith("onedrive") for part in directory.parts)
            or any(directory.is_relative_to(item) or item.is_relative_to(directory)
                   for item in (*blocked, *sync_paths))):
        raise ValueError("Choose a separate non-synced private state directory.")


@contextmanager
def open_store(directory: Path, *, create: bool = False):
    database = directory / "freight-private.sqlite3"
    if database.resolve() != database or any((directory / f"{database.name}{suffix}").is_symlink()
                                             for suffix in ("-wal", "-journal", "-shm")):
        raise OSError("Redirected application database.")
    if not create and not database.is_file():
        raise FileNotFoundError("Application storage has not been initialized.")
    # 0600 applies on POSIX. On Windows the directory must have a restricted inherited ACL.
    if create and not database.exists():
        try:
            fd = os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    db = sqlite3.connect(database, timeout=20)
    try:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        identity = db.execute("PRAGMA application_id").fetchone()[0]
        if identity == 0 and create and not db.execute("SELECT 1 FROM sqlite_schema").fetchone():
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.execute("CREATE TABLE store_metadata (key_check BLOB NOT NULL)")
            db.execute("""CREATE TABLE evidence (id TEXT PRIMARY KEY, kind TEXT NOT NULL, job TEXT,
                        payload TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL)""")
            db.execute("CREATE INDEX evidence_job ON evidence(job)")
            db.execute("""CREATE TABLE vault (token TEXT PRIMARY KEY, kind TEXT NOT NULL,
                        ciphertext BLOB NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL)""")
            db.execute("""CREATE TABLE search_index (id TEXT PRIMARY KEY, payload TEXT NOT NULL,
                        created_at TEXT NOT NULL, expires_at TEXT NOT NULL)""")
            db.execute("""CREATE TABLE run_log (id INTEGER PRIMARY KEY, summary TEXT NOT NULL,
                        created_at TEXT NOT NULL, expires_at TEXT NOT NULL)""")
        elif identity != APPLICATION_ID:
            raise sqlite3.DatabaseError("Unexpected application database.")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def persist(db, records, vault, summary, days, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    vault.verify_store_key(db, create=True)
    expire = (now + timedelta(days=days["private"])).isoformat()
    db.execute("DELETE FROM evidence")
    # The index belongs to the previous snapshot and must be rebuilt from masked data.
    db.execute("DELETE FROM search_index WHERE id NOT LIKE 'rag-%'")
    db.executemany("INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?)",
                   ((row["id"], row["kind"], row.get("job"), json.dumps(row, default=decimal_json), now.isoformat(), expire)
                    for row in records))
    vault.flush(db, now, days["vault"])
    db.execute("INSERT INTO run_log (summary, created_at, expires_at) VALUES (?, ?, ?)",
               (json.dumps(summary), now.isoformat(), (now + timedelta(days=days["log"])).isoformat()))
    purge(db, days, now=now)


def decimal_json(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError("Unsupported value in application storage.")


def purge(db, days, *, now=None, categories=(), erase=False):
    """Delete expired or explicitly selected application-owned rows, never source files."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    deleted = {}
    staff_store = db.execute("SELECT 1 FROM sqlite_schema WHERE name='tickets'").fetchone()
    if staff_store and erase and "private" in (categories or TABLES):
        if db.execute("SELECT 1 FROM ticket_outbox WHERE state='sending'").fetchone():
            raise ValueError("Wait for the active delivery before erasing private ticket data.")
        db.execute("DELETE FROM reply_versions")
        db.execute("UPDATE ticket_outbox SET state='cancelled' WHERE state='pending'")
        deleted["tickets_redacted"] = db.execute("""UPDATE tickets SET sealed_chat=NULL,message=NULL,summary='Expired request',
            job=NULL,party=NULL,cites='[]',status='expired',reason='retention_expired',review_since=NULL,
            lease=NULL,lease_until=NULL WHERE status<>'expired'""").rowcount
    if staff_store and erase and "log" in (categories or TABLES):
        deleted["ticket_audit"] = db.execute("DELETE FROM ticket_audit").rowcount
    for category in categories or TABLES:
        table = TABLES[category]
        if erase:
            deleted[category] = db.execute(f"DELETE FROM {table}").rowcount
        else:
            # Shortening a setting also applies to data already stored.
            cutoff = (now - timedelta(days=days[category])).isoformat()
            deleted[category] = db.execute(f"DELETE FROM {table} WHERE expires_at <= ? OR created_at <= ?",
                                           (now.isoformat(), cutoff)).rowcount
    if deleted.get("private"):
        removed = db.execute("DELETE FROM search_index WHERE id NOT LIKE 'rag-%' AND id NOT IN (SELECT id FROM evidence)").rowcount
        deleted["index"] = deleted.get("index", 0) + removed
    if "index" in (categories or TABLES) or "log" in (categories or TABLES):
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'rag_cache'").fetchone():
            if erase and ({"index", "log"} & set(categories or TABLES)):
                db.execute("DELETE FROM rag_cache")
            else:
                db.execute("DELETE FROM rag_cache WHERE expires_at <= ?", (now.isoformat(),))
            if erase and "index" in (categories or TABLES):
                db.execute("DELETE FROM rag_metadata")
    return deleted
