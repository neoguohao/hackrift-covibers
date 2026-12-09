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

# Registered sessions always store a nonempty Fernet token.
_DEMO_TOKEN = b""
_SESSION_SECONDS = 3600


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
    _start_session(_cipher().encrypt(access_token.encode()), expires_at)


def start_demo_session() -> None:
    _start_session(_DEMO_TOKEN, int(time.time()) + _SESSION_SECONDS)


def _start_session(token: bytes, expires_at: int) -> None:
    handle = secrets.token_urlsafe(32)
    now = int(time.time())
    with _database() as db:
        db.execute("DELETE FROM sessions WHERE expires <= ? OR id = ?",
                   (now, _digest(session.get("sid", ""))))
        db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (
            _digest(handle), token, min(expires_at, now + _SESSION_SECONDS),
        ))
    session.clear()
    session["sid"] = handle


def _active_token() -> bytes | None:
    if "sid" not in session:
        return None
    with _database() as db:
        row = db.execute("SELECT token FROM sessions WHERE id = ? AND expires > ?",
                         (_digest(session["sid"]), int(time.time()))).fetchone()
    if row:
        return row[0]
    end_session()
    return None


def is_demo_session() -> bool:
    """Check the current session's server-side demo permission and expiry."""
    return _active_token() == _DEMO_TOKEN


def access_token() -> str | None:
    return _registered_token(_active_token())


def session_kind() -> str:
    """Identify the local session for navigation without contacting Supabase."""
    token = _active_token()
    if token == _DEMO_TOKEN:
        return "demo"
    return "registered" if _registered_token(token) else "anonymous"


def _registered_token(token: bytes | None) -> str | None:
    if token is None or token == _DEMO_TOKEN:
        return None
    try:
        return _cipher().decrypt(token).decode()
    except InvalidToken:
        end_session()
        return None


def end_session() -> None:
    if "sid" in session:
        with _database() as db:
            db.execute("DELETE FROM sessions WHERE id = ?", (_digest(session["sid"]),))
    session.clear()
