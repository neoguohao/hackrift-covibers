"""Short-lived app sessions shared by workers on a single service instance."""

import base64
from contextlib import closing, contextmanager
import hashlib
import hmac
from pathlib import Path
import secrets
import sqlite3
import time

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, session


def _cipher() -> Fernet:
    key = current_app.secret_key.encode()
    derived = hmac.digest(key, b"stage-auth/access-token/v1", "sha256")
    return Fernet(base64.urlsafe_b64encode(derived))


@contextmanager
def _database():
    path = Path(current_app.instance_path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path / "auth-sessions.sqlite3")) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS sessions "
            "(id TEXT PRIMARY KEY, token BLOB NOT NULL, expires INTEGER NOT NULL)"
        )
        yield db


def _digest(handle: str) -> str:
    return hashlib.sha256(handle.encode()).hexdigest()


def start_session(access_token: str, expires_at: int) -> None:
    handle = secrets.token_urlsafe(32)
    now = int(time.time())
    with _database() as db:
        db.execute("DELETE FROM sessions WHERE expires <= ? OR id = ?",
                   (now, _digest(session.get("sid", ""))))
        db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (
            _digest(handle), _cipher().encrypt(access_token.encode()),
            min(expires_at, now + 3600),
        ))
    session.clear()
    session["sid"] = handle


def access_token() -> str | None:
    if "sid" not in session:
        return None
    with _database() as db:
        row = db.execute("SELECT token FROM sessions WHERE id = ? AND expires > ?",
                         (_digest(session["sid"]), int(time.time()))).fetchone()
    if row:
        try:
            return _cipher().decrypt(row[0]).decode()
        except InvalidToken:
            pass
    end_session()
    return None


def end_session() -> None:
    if "sid" in session:
        with _database() as db:
            db.execute("DELETE FROM sessions WHERE id = ?", (_digest(session["sid"]),))
    session.clear()
