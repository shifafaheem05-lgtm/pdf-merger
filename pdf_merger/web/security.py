"""Security helpers: password policy, safe redirects, security headers, CSV-injection guard."""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from flask import current_app, request

_COMMON = {
    "password", "password1", "passw0rd", "qwerty123", "letmein123", "welcome123", "admin12345",
    "1234567890", "iloveyou12", "changeme123", "pdfmerger1",
}
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s.]{2,}$")


def normalize_email(raw: str) -> str:
    return (raw or "").strip().lower()


def valid_email(email: str) -> bool:
    return len(email) <= 254 and bool(EMAIL_RE.match(email))


def password_problem(password: str, email: str = "", name: str = "") -> str | None:
    """Return a human-readable reason the password is unacceptable, or None."""
    minimum = current_app.config["PASSWORD_MIN_LENGTH"]
    if len(password) < minimum:
        return f"Password must be at least {minimum} characters long."
    if len(password) > 128:
        return "Password must be at most 128 characters long."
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
        response.headers.setdefault("Cache-Control", "no-store")  # pages hold private data
    if current_app.config["HSTS_ENABLED"]:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response
