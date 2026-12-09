"""Short-lived app sessions shared by workers on a single service instance."""

import base64
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import sqlite3
import time

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, session

from ..wastematch.contracts import RecognitionResult

# Registered sessions always store a nonempty Fernet token.
_DEMO_TOKEN = b""
_SESSION_SECONDS = 3600
_EXPIRED_SESSION_BATCH = 100


@dataclass(frozen=True)
class SnapDraft:
    weight_kg: float
    recognition: RecognitionResult
    manual_category: str | None = None
    food_confirmed: bool = False
    revision: str | None = None
    approved_sample: bool = False
    contribution: str | None = None
    personal_booking: dict | None = None
    category_confirmed: bool = False


def _cipher() -> Fernet:
    key = current_app.secret_key.encode()
    derived = hmac.digest(key, b"stage-auth/access-token/v1", "sha256")
    return Fernet(base64.urlsafe_b64encode(derived))


@contextmanager
def _database():
    path = Path(current_app.instance_path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path / "auth-sessions.sqlite3")) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute(
            "CREATE TABLE IF NOT EXISTS sessions "
            "(id TEXT PRIMARY KEY, token BLOB NOT NULL, expires INTEGER NOT NULL, sample_outlet_id TEXT)"
        )
        yield db


@contextmanager
def _snap_database():
    with _database() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS snap_drafts ("
            "session_id TEXT PRIMARY KEY NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, "
            "weight_kg REAL NOT NULL, recognition TEXT NOT NULL)"
        )
        yield db


def save_snap_draft(draft: SnapDraft) -> bool:
    """Replace the current session's draft only while the session is active."""
    if "sid" not in session:
        return False
    with _snap_database() as db:
        cursor = db.execute(
            "INSERT INTO snap_drafts (session_id, weight_kg, recognition) "
            "SELECT id, ?, ? FROM sessions WHERE id = ? AND expires > ? "
            "ON CONFLICT(session_id) DO UPDATE SET weight_kg = excluded.weight_kg, "
            "recognition = excluded.recognition",
            (draft.weight_kg, json.dumps({**draft.recognition, "revision": secrets.token_urlsafe(16),
                                          "approved_sample": draft.approved_sample}),
             _digest(session["sid"]), int(time.time())),
        )
        return cursor.rowcount == 1


def get_snap_draft() -> SnapDraft | None:
    """Read the active session's latest draft without accepting a client-supplied ID."""
    if "sid" not in session:
        return None
    with _snap_database() as db:
        row = db.execute(
            "SELECT weight_kg, recognition FROM snap_drafts JOIN sessions "
            "ON snap_drafts.session_id = sessions.id WHERE sessions.id = ? AND expires > ?",
            (_digest(session["sid"]), int(time.time())),
        ).fetchone()
    if not row:
        return None
    recognition = json.loads(row[1])
    manual_category = recognition.pop("manual_category", None)
    food_confirmed = recognition.pop("food_confirmed", False) is True
    revision = recognition.pop("revision", None)
    approved_sample = recognition.pop("approved_sample", False) is True
    contribution = recognition.pop("contribution", None)
    personal_booking = recognition.pop("personal_booking", None)
    category_confirmed = recognition.pop("category_confirmed", False) is True
    return SnapDraft(row[0], recognition, manual_category, food_confirmed, revision,
                     approved_sample, contribution, personal_booking, category_confirmed)


def select_snap_category(
    override: str | None, revision: str | None, *, food_confirmed: bool, selection_changed: bool,
) -> bool:
    """Save confirmation and invalidate collection state only for a changed selection."""
    if "sid" not in session:
        return False
    with _snap_database() as db:
        cursor = db.execute(
            "UPDATE snap_drafts SET recognition = "
            "json_set(CASE WHEN ? THEN "
            "json_set(json_remove(recognition, '$.contribution', '$.personal_booking'), '$.revision', ?) "
            "ELSE recognition END, '$.manual_category', ?, '$.food_confirmed', json(?), "
            "'$.category_confirmed', json('true')) "
            "WHERE json_extract(recognition, '$.revision') IS ? "
            "AND session_id IN (SELECT id FROM sessions WHERE id = ? AND expires > ?)",
            (selection_changed, secrets.token_urlsafe(16), override, json.dumps(food_confirmed),
             revision, _digest(session["sid"]), int(time.time())),
        )
        return cursor.rowcount == 1


def save_collection_state(revision: str, contribution: str, *, booking: dict | None = None) -> bool:
    """Update only the still-current Snap draft, with booking gated on confirmation."""
    if not revision or "sid" not in session:
        return False
    with _snap_database() as db:
        session_id = _digest(session["sid"])
        now = int(time.time())
        if booking is None:
            cursor = db.execute(
                "UPDATE snap_drafts SET recognition = json_set(recognition, '$.contribution', ?) "
                "WHERE json_extract(recognition, '$.revision') = ? "
                "AND session_id IN (SELECT id FROM sessions WHERE id = ? AND expires > ?)",
                (contribution, revision, session_id, now),
            )
        else:
            cursor = db.execute(
                "UPDATE snap_drafts SET recognition = json_set(recognition, '$.personal_booking', json(?)) "
                "WHERE json_extract(recognition, '$.revision') = ? "
                "AND json_extract(recognition, '$.contribution') = ? "
                "AND session_id IN (SELECT id FROM sessions WHERE id = ? AND expires > ?)",
                (json.dumps(booking), revision, contribution, session_id, now),
            )
        return cursor.rowcount == 1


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
        # Session starts sweep a bounded batch. The foreign key also removes each draft.
        db.execute("CREATE INDEX IF NOT EXISTS sessions_by_expiry ON sessions (expires)")
        db.execute(
            "DELETE FROM sessions WHERE id IN "
            "(SELECT id FROM sessions WHERE expires <= ? ORDER BY expires LIMIT ?)",
            (now, _EXPIRED_SESSION_BATCH),
        )
        if "sid" in session:
            db.execute("DELETE FROM sessions WHERE id = ?", (_digest(session["sid"]),))
        db.execute("INSERT INTO sessions (id, token, expires) VALUES (?, ?, ?)", (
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


def _has_outlet_column(db) -> bool:
    return any(row[1] == "sample_outlet_id" for row in db.execute("PRAGMA table_info(sessions)"))


def get_sample_outlet() -> str | None:
    with _database() as db:
        if not _has_outlet_column(db):
            return None
        row = db.execute("SELECT sample_outlet_id FROM sessions WHERE id = ? AND expires > ?",
                         (_digest(session.get("sid", "")), int(time.time()))).fetchone()
    return row[0] if row else None


def set_sample_outlet(outlet_id: str) -> bool:
    with _snap_database() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _has_outlet_column(db):
            # Upgrade existing temporary session stores only when an association is saved.
            db.execute("ALTER TABLE sessions ADD COLUMN sample_outlet_id TEXT")
        session_id = _digest(session.get("sid", ""))
        row = db.execute("SELECT sample_outlet_id FROM sessions WHERE id = ? AND expires > ?",
                         (session_id, int(time.time()))).fetchone()
        if not row:
            return False
        if row[0] != outlet_id:
            db.execute("UPDATE sessions SET sample_outlet_id = ? WHERE id = ?", (outlet_id, session_id))
            db.execute(
                "UPDATE snap_drafts SET recognition = "
                "json_set(json_remove(recognition, '$.contribution', '$.personal_booking'), '$.revision', ?) "
                "WHERE session_id = ?", (secrets.token_urlsafe(16), session_id),
            )
        return True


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
