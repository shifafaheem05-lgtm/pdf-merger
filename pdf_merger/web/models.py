from __future__ import annotations

from datetime import datetime, timedelta, timezone

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, Index
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db

ROLES = ("admin", "user")
OPERATIONS = ("merge", "split", "extract", "rotate")
STATUSES = ("done", "failed")


def utcnow() -> datetime:
    """Naive UTC time (SQLite drops tzinfo anyway, so we store UTC consistently)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('admin','user')", name="role_valid"),)

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(254), nullable=False, unique=True)  # stored lower-case
    name = db.Column(db.String(80), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(10), nullable=False, default="user")
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    last_login_at = db.Column(db.DateTime)
    failed_logins = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime)

    jobs = db.relationship("Job", back_populates="user", cascade="all, delete-orphan", passive_deletes=True)

    @property
    def is_active(self) -> bool:  # Flask-Login hook
        return bool(self.active)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)  # scrypt, salted

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def is_locked(self) -> bool:
        return bool(self.locked_until and self.locked_until > utcnow())


class LoginSession(db.Model):
    """One row per signed-in browser. The cookie holds a random token; deleting the row signs that
    browser out for good (logout, password change, disabled account), even if the cookie is copied."""
    __tablename__ = "login_sessions"
    __table_args__ = (Index("ix_login_sessions_user", "user_id"),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)  # sha256 of the cookie token
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    last_seen_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    user_agent = db.Column(db.String(200))


class Job(db.Model):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("operation IN ('merge','split','extract','rotate')", name="operation_valid"),
        CheckConstraint("status IN ('done','failed')", name="status_valid"),
        Index("ix_jobs_user_created", "user_id", "created_at"),
        Index("ix_jobs_status", "status"),
        Index("ix_jobs_expires", "expires_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    operation = db.Column(db.String(10), nullable=False)
    status = db.Column(db.String(10), nullable=False)
    input_names = db.Column(db.JSON, nullable=False, default=list)
    params = db.Column(db.JSON, nullable=False, default=dict)  # never contains passwords
    output_name = db.Column(db.String(255))  # download file name
    stored_name = db.Column(db.String(64))  # random name on disk; NULL once purged/deleted
    output_size = db.Column(db.Integer, nullable=False, default=0)
    pages = db.Column(db.Integer)
    error = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    expires_at = db.Column(db.DateTime)

    user = db.relationship("User", back_populates="jobs")

    @property
    def expired(self) -> bool:
        return bool(self.expires_at and self.expires_at <= utcnow())

    @property
    def available(self) -> bool:
        return self.status == "done" and bool(self.stored_name) and not self.expired

    @staticmethod
    def expiry(days: int) -> datetime:
        return utcnow() + timedelta(days=days)


class ActivityLog(db.Model):
    __tablename__ = "activity_logs"
    __table_args__ = (
        Index("ix_activity_created", "created_at"),
        Index("ix_activity_user", "user_id"),
        Index("ix_activity_action", "action"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    actor = db.Column(db.String(254))  # e-mail at the time (kept even if the user is deleted)
    action = db.Column(db.String(40), nullable=False)
    detail = db.Column(db.String(500), nullable=False, default="")
    ip = db.Column(db.String(45))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    user = db.relationship("User")
