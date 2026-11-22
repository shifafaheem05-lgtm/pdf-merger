from __future__ import annotations

from flask import request
from flask_login import current_user

from .extensions import db
from .models import ActivityLog


def log_activity(action: str, detail: str = "", user=None, actor: str | None = None) -> None:
    """Add an audit row to the current DB session (the caller commits)."""
    if user is None and current_user and current_user.is_authenticated:
        user = current_user
    db.session.add(ActivityLog(
        user_id=user.id if user is not None else None,
        actor=actor or (user.email if user is not None else None),
        action=action,
        detail=detail[:500],
        ip=(request.remote_addr or "")[:45] if request else None,
    ))
