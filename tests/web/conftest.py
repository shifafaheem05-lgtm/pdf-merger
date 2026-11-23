import io
import os

import pytest
from pypdf import PdfReader, PdfWriter

from pdf_merger.web import create_app
from pdf_merger.web.extensions import db
from pdf_merger.web.models import User

PASSWORD = "Str0ng-Passw0rd!"


def make_pdf_bytes(widths, password=None) -> bytes:
    w = PdfWriter()
    for width in widths:
        w.add_blank_page(width=width, height=100)
    if password:
        w.encrypt(password)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def widths_of(data: bytes):
    return [round(float(p.mediabox.width)) for p in PdfReader(io.BytesIO(data)).pages]


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-secret-key-" + "x" * 32,
        # Set TEST_DATABASE_URL=postgresql://... to run the whole suite against PostgreSQL.
        "SQLALCHEMY_DATABASE_URI": os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'test.db'}",
        "STORAGE_DIR": str(tmp_path / "storage"),
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False,
        "PAGE_SIZE": 3, "SESSION_COOKIE_SECURE": False,
    })
    from flask import g

    # The fixture keeps one app context open for the whole test; production gets a fresh one per
    # request. Drop Flask-Login's per-request user cache so each test request behaves like production.
    app.before_request(lambda: (g.pop("_login_user", None), None)[1])
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


@pytest.fixture
def client(app):
    return app.test_client()


def add_user(email="alice@example.com", name="Alice", role="user", password=PASSWORD, active=True):
    u = User(email=email, name=name, role=role, active=active)
    u.set_password(password)
    db.session.add(u)
    db.session.commit()
    return u


def login(client, email="alice@example.com", password=PASSWORD, **kw):
    return client.post("/login", data={"email": email, "password": password}, **kw)


@pytest.fixture
def alice(app):
    return add_user()


@pytest.fixture
def admin(app):
    return add_user("root@example.com", "Root", role="admin")


@pytest.fixture
def user_client(app, alice):
    c = app.test_client()
    assert login(c).status_code == 302
    return c


@pytest.fixture
def admin_client(app, admin):
    c = app.test_client()
    assert login(c, "root@example.com").status_code == 302
    return c


def upload(client, op, files, data=None, **kw):
    """files: list of (name, bytes)."""
    payload = dict(data or {})
    payload["files"] = [(io.BytesIO(b), n) for n, b in files]
    return client.post(f"/new/{op}", data=payload, content_type="multipart/form-data", **kw)
