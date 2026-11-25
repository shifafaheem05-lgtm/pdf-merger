"""Server-side login sessions: lets us really sign people out (logout, password change, disable)."""
from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from flask import current_app, request, session

from .extensions import db
from .models import LoginSession, utcnow

_TOUCH_EVERY = timedelta(minutes=5)  # do not write to the database on every single request


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _current_hash() -> str | None:
    sid = session.get("sid")
    return _hash(sid) if isinstance(sid, str) and sid else None


def start(user) -> None:
    """Create a session row for a fresh login and remember its token in the cookie."""
    token = secrets.token_urlsafe(32)
    ua = (request.user_agent.string or "")[:200]
    db.session.add(LoginSession(user_id=user.id, token_hash=_hash(token), user_agent=ua))
    session["sid"] = token


def is_valid(user_id: int) -> bool:
    """True if this browser's cookie belongs to a live session of that user (also refreshes it)."""
    digest = _current_hash()
    if not digest:
        return False
    row = db.session.scalar(db.select(LoginSession).where(LoginSession.token_hash == digest, LoginSession.user_id == user_id))
    if row is None:
        return False
    now = utcnow()
    if now - row.last_seen_at > current_app.config["PERMANENT_SESSION_LIFETIME"]:
        db.session.delete(row)
        db.session.commit()
        return False
    if now - row.last_seen_at > _TOUCH_EVERY:
        row.last_seen_at = now
        db.session.commit()
    return True


def end_current() -> None:
    digest = _current_hash()
    if digest:
        db.session.execute(db.delete(LoginSession).where(LoginSession.token_hash == digest))
    session.pop("sid", None)


def end_others(user_id: int) -> None:
    """Sign the user out everywhere except in this browser (used after a password change)."""
    stmt = db.delete(LoginSession).where(LoginSession.user_id == user_id)
    digest = _current_hash()
    if digest:
        stmt = stmt.where(LoginSession.token_hash != digest)
    db.session.execute(stmt)


def end_all(user_id: int) -> None:
    db.session.execute(db.delete(LoginSession).where(LoginSession.user_id == user_id))


def purge_stale() -> int:
    cutoff = utcnow() - current_app.config["PERMANENT_SESSION_LIFETIME"]
    return db.session.execute(db.delete(LoginSession).where(LoginSession.last_seen_at < cutoff)).rowcount
