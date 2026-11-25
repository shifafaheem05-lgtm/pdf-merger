"""Security helpers: password policy, safe redirects, security headers, CSV-injection guard."""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from flask import current_app, request

_COMMON = {
    "password", "password1", "passw0rd", "qwerty123", "letmein123", "welcome123", "admin12345",
    "1234567890", "iloveyou12", "changeme123", "pdfmerger1",
}
EMAIL_RE = re.compile(r"^[\w.+'%-]{1,64}@(?:[\w-]+\.)+[^\W\d_][\w-]*[^\W_]$")  # letters/digits and . + ' % - only
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # all control characters except tab and newline


def has_control_chars(value: str) -> bool:
    return bool(value and _CONTROL.search(value))


def clean_text(value, maxlen: int = 200) -> str:
    """Trim, drop control characters (PostgreSQL rejects NUL bytes) and cap the length."""
    return _CONTROL.sub("", (value or "")).strip()[:maxlen]


def normalize_email(raw: str) -> str:
    return (raw or "").strip().lower()


def valid_email(email: str) -> bool:
    if len(email) > 254 or not EMAIL_RE.match(email):
        return False
    local = email.rsplit("@", 1)[0]
    return not (local.startswith(".") or local.endswith(".") or ".." in local)


def password_problem(password: str, email: str = "", name: str = "") -> str | None:
    """Return a human-readable reason the password is unacceptable, or None."""
    minimum = current_app.config["PASSWORD_MIN_LENGTH"]
    if len(password) < minimum:
        return f"Password must be at least {minimum} characters long."
    if len(password) > 128:
        return "Password must be at most 128 characters long."
    if has_control_chars(password):
        return "Password contains characters that are not allowed."
    if password.isdigit() or password.isalpha():
        return "Password must mix letters with digits or symbols."
    low = password.lower()
    if low in _COMMON or (email and low == email.split("@")[0].lower()) or (name and low == name.lower()):
        return "That password is too easy to guess."
    return None


def is_safe_next(target: str | None) -> bool:
    """Only allow redirects to a path on this same site (blocks open-redirect attacks)."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return False
    ref, test = urlparse(request.host_url), urlparse(urljoin(request.host_url, target))
    return test.scheme in ("http", "https") and ref.netloc == test.netloc


def csv_safe(value) -> str:
    """Neutralise spreadsheet formula injection in exported cells."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def add_security_headers(response):
    response.headers.setdefault("Content-Security-Policy", CSP)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.endpoint and request.endpoint != "static":
        response.headers["Cache-Control"] = "private, no-store"  # pages and downloads hold private data
    if current_app.config["HSTS_ENABLED"]:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response
