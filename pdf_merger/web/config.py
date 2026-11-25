"""Configuration, read from environment variables (see .env.example). No secrets live in code."""
from __future__ import annotations

import os
from datetime import timedelta


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        raise RuntimeError(f"{name} must be an integer") from None


def build_config(env_name: str) -> dict:
    production = env_name == "production"
    uri = os.environ.get("DATABASE_URL")
    if uri:
        # Hosts hand out postgres:// or postgresql://; make both use the installed psycopg 3 driver.
        for prefix in ("postgres://", "postgresql://"):
            if uri.startswith(prefix):
                uri = "postgresql+psycopg://" + uri[len(prefix):]
                break
    return {
        "APP_ENV": env_name,
        "SECRET_KEY": os.environ.get("SECRET_KEY"),
        "SQLALCHEMY_DATABASE_URI": uri,  # None -> SQLite file in the instance folder
        "STORAGE_DIR": os.environ.get("STORAGE_DIR"),  # None -> <instance>/storage
        # sessions / cookies
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": _bool("COOKIE_SECURE", production),
        "REMEMBER_COOKIE_SECURE": _bool("COOKIE_SECURE", production),
        "REMEMBER_COOKIE_HTTPONLY": True,
        "PERMANENT_SESSION_LIFETIME": timedelta(hours=_int("SESSION_HOURS", 8)),
        "HSTS_ENABLED": _bool("HSTS_ENABLED", production),
        # limits
        "MAX_CONTENT_LENGTH": _int("MAX_UPLOAD_MB", 50) * 1024 * 1024,
        "MAX_FILES_PER_JOB": _int("MAX_FILES_PER_JOB", 20),
        "MAX_PAGES_PER_JOB": _int("MAX_PAGES_PER_JOB", 2000),
        "USER_QUOTA_MB": _int("USER_QUOTA_MB", 200),
        "RETENTION_DAYS": _int("RETENTION_DAYS", 7),
        "ACTIVITY_RETENTION_DAYS": _int("ACTIVITY_RETENTION_DAYS", 365),
        "PAGE_SIZE": _int("PAGE_SIZE", 10),
        # accounts
        "ALLOW_REGISTRATION": _bool("ALLOW_REGISTRATION", True),
        "LOGIN_MAX_ATTEMPTS": _int("LOGIN_MAX_ATTEMPTS", 5),
        "LOCKOUT_MINUTES": _int("LOCKOUT_MINUTES", 15),
        "PASSWORD_MIN_LENGTH": _int("PASSWORD_MIN_LENGTH", 10),
        # rate limiting (use a shared store such as redis:// when running several workers)
        "RATELIMIT_ENABLED": _bool("RATELIMIT_ENABLED", True),
        "RATELIMIT_STORAGE_URI": os.environ.get("RATELIMIT_STORAGE_URI", "memory://"),
        "RATELIMIT_HEADERS_ENABLED": True,
        "JOBS_PER_HOUR": _int("JOBS_PER_HOUR", 60),
        # reverse proxy: number of trusted proxy hops in front of the app (0 = none)
        "PROXY_HOPS": _int("PROXY_HOPS", 0),
        "LOG_LEVEL": os.environ.get("LOG_LEVEL", "INFO"),
        "WTF_CSRF_TIME_LIMIT": None,  # token lives as long as the session
        # Test connections before use: after a database restart the first request must not fail.
        "SQLALCHEMY_ENGINE_OPTIONS": {"pool_pre_ping": True, "pool_recycle": 1800},
    }
