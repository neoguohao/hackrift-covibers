"""Short-lived upload limits shared by workers on a single instance."""

from contextlib import closing, contextmanager
import hashlib
from pathlib import Path
import secrets
import sqlite3
import time

from flask import current_app

WINDOW_SECONDS = 60
SESSION_LIMIT = 6
INSTANCE_LIMIT = 20
CONCURRENT_LIMIT = 2
LEASE_SECONDS = 120


@contextmanager
def upload_slot(session_id):
    """Count attempts and reserve a processing slot before image decoding."""
    path = Path(current_app.instance_path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    owner = hashlib.sha256(session_id.encode()).hexdigest()
    claim = secrets.token_hex(16)
    with closing(sqlite3.connect(path / "upload-limits.sqlite3", timeout=1)) as db:
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS upload_attempts ("
                "id TEXT PRIMARY KEY, owner TEXT NOT NULL, attempted REAL NOT NULL, lease REAL NOT NULL)"
            )
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            cutoff = now - WINDOW_SECONDS
            db.execute("DELETE FROM upload_attempts WHERE attempted <= ? AND lease <= ?", (cutoff, now))
            total, own, active = db.execute(
                "SELECT count(CASE WHEN attempted > ? THEN 1 END), "
                "count(CASE WHEN attempted > ? AND owner = ? THEN 1 END), "
                "count(CASE WHEN lease > ? THEN 1 END) FROM upload_attempts",
                (cutoff, cutoff, owner, now),
            ).fetchone()
            allowed = total < INSTANCE_LIMIT and own < SESSION_LIMIT and active < CONCURRENT_LIMIT
            if allowed:
                db.execute("INSERT INTO upload_attempts VALUES (?, ?, ?, ?)",
                           (claim, owner, now, now + LEASE_SECONDS))
        try:
            yield allowed
        finally:
            if allowed:
                try:
                    with db:
                        db.execute("UPDATE upload_attempts SET lease = 0 WHERE id = ?", (claim,))
                except sqlite3.Error:
                    # A failed release expires on its own, including after a worker exits.
                    current_app.logger.warning("Upload slot could not be released")
