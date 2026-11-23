import os

import pytest
from click.testing import CliRunner

from pdf_merger.web import create_app
from pdf_merger.web.extensions import db
from pdf_merger.web.models import ActivityLog, User

from .conftest import PASSWORD, add_user, login, make_pdf_bytes, upload


# ------------------------------------------------------------ role-based access
@pytest.mark.parametrize("url", ["/admin/", "/admin/users", "/admin/users/new", "/admin/activity", "/admin/activity.csv"])
def test_regular_user_gets_403_on_admin_pages(user_client, url):
    assert user_client.get(url).status_code == 403


def test_regular_user_cannot_post_admin_actions(user_client, alice):
    assert user_client.post(f"/admin/users/{alice.id}/role", data={"role": "admin"}).status_code == 403
    assert user_client.post("/admin/users/new", data={"email": "x@example.com"}).status_code == 403
    assert db.session.get(User, alice.id).role == "user"


def test_admin_pages_render(admin_client, alice):
    upload(admin_client, "extract", [("a.pdf", make_pdf_bytes([100, 100]))], {"pages": "1"})
    for url in ["/admin/", "/admin/users", "/admin/users?q=alice", "/admin/users/new", "/admin/activity",
                "/admin/activity?q=extract&action=job_done"]:
        assert admin_client.get(url).status_code == 200, url
    html = admin_client.get("/admin/").get_data(as_text=True)
    assert "pages produced" in html and "Jobs, last 7 days" in html


def test_admin_creates_user_and_validates(admin_client):
    bad = admin_client.post("/admin/users/new", data={"name": "N", "email": "n@example.com", "role": "user", "password": "weak"})
    assert bad.status_code == 400
    bad = admin_client.post("/admin/users/new", data={"name": "N", "email": "n@example.com", "role": "superuser", "password": PASSWORD})
    assert bad.status_code == 400
    ok = admin_client.post("/admin/users/new", data={"name": "N", "email": "N@Example.com", "role": "user", "password": PASSWORD})
    assert ok.status_code == 302 and db.session.scalar(db.select(User).where(User.email == "n@example.com"))
    dup = admin_client.post("/admin/users/new", data={"name": "N", "email": "n@example.com", "role": "user", "password": PASSWORD})
    assert dup.status_code == 400


def test_admin_disable_enable_and_role(admin_client, alice):
    admin_client.post(f"/admin/users/{alice.id}/active", data={"active": "0"})
    assert not db.session.get(User, alice.id).active
    admin_client.post(f"/admin/users/{alice.id}/active", data={"active": "1"})
    assert db.session.get(User, alice.id).active
    admin_client.post(f"/admin/users/{alice.id}/role", data={"role": "admin"})
    assert db.session.get(User, alice.id).is_admin
    assert admin_client.post(f"/admin/users/{alice.id}/role", data={"role": "bogus"}).status_code == 400
    assert admin_client.post("/admin/users/9999/active", data={"active": "0"}).status_code == 404


def test_cannot_lock_yourself_or_last_admin_out(admin_client, admin):
    admin_client.post(f"/admin/users/{admin.id}/active", data={"active": "0"})
    admin_client.post(f"/admin/users/{admin.id}/role", data={"role": "user"})
    u = db.session.get(User, admin.id)
    assert u.active and u.is_admin


def test_last_active_admin_protected_from_other_admin(app, admin_client, admin):
    other = add_user("two@example.com", "Two", role="admin")
    admin_client.post(f"/admin/users/{other.id}/active", data={"active": "0"})  # ok: root remains
    assert not db.session.get(User, other.id).active
    # Re-enable, then demote root's peer while only the peer + root exist: allowed; but never zero admins.
    admin_client.post(f"/admin/users/{other.id}/active", data={"active": "1"})
    admin_client.post(f"/admin/users/{other.id}/role", data={"role": "user"})
    assert db.session.get(User, admin.id).is_admin


def test_admin_unlock(admin_client, alice):
    from pdf_merger.web.models import utcnow
    from datetime import timedelta
    db.session.get(User, alice.id).locked_until = utcnow() + timedelta(hours=1)
    db.session.commit()
    admin_client.post(f"/admin/users/{alice.id}/unlock")
    assert not db.session.get(User, alice.id).is_locked()


def test_activity_log_records_admin_actions_and_exports_csv(admin_client, alice):
    admin_client.post(f"/admin/users/{alice.id}/active", data={"active": "0"})
    actions = [a.action for a in db.session.scalars(db.select(ActivityLog))]
    assert "admin_user_disabled" in actions
    r = admin_client.get("/admin/activity.csv")
    assert r.mimetype == "text/csv" and r.get_data(as_text=True).startswith("id,time_utc,actor,action,detail,ip")
    assert "admin_user_disabled" in r.get_data(as_text=True)


# ------------------------------------------------------------ CSRF & headers
def test_csrf_enforced(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "k" * 40, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'c.db'}",
                      "STORAGE_DIR": str(tmp_path / "s"), "RATELIMIT_ENABLED": False})  # CSRF left ON
    with app.app_context():
        db.create_all()
        add_user()
        c = app.test_client()
        r = c.post("/login", data={"email": "alice@example.com", "password": PASSWORD})
        assert r.status_code == 302 and r.headers["Location"].endswith("/login")  # expired form -> back to sign-in
        assert b"session expired" in c.get("/login").data
        import re
        token = re.search(r'name="csrf_token" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
        r = c.post("/login", data={"email": "alice@example.com", "password": PASSWORD, "csrf_token": token})
        assert r.status_code == 302
        # state-changing action without a token is refused, with a valid session
        assert c.post("/logout").status_code == 400
        db.session.remove(); db.engine.dispose()


def test_security_headers_and_cookie_flags(client, alice):
    r = client.get("/login")
    csp = r.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Cache-Control"] == "private, no-store"
    cookie = login(client).headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie


def test_no_inline_scripts_or_styles_in_templates():
    import pathlib, re
    root = pathlib.Path("pdf_merger/web/templates")
    for f in root.rglob("*.html"):
        text = f.read_text()
        assert not re.search(r"<script(?![^>]*\bsrc=)", text), f
        assert " style=" not in text and "<style" not in text, f
        assert not re.search(r"\son[a-z]+=", text), f


def test_error_pages(user_client, client):
    r = client.get("/nope")
    assert r.status_code == 404 and b"Page not found" in r.data
    assert user_client.get("/admin/").status_code == 403


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json["status"] == "ok"


def test_static_assets_served(client):
    assert client.get("/static/style.css").status_code == 200 and client.get("/static/app.js").status_code == 200


def test_production_requires_strong_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app({"SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'p.db'}", "STORAGE_DIR": str(tmp_path / "s")})
    with pytest.raises(RuntimeError, match="too short"):
        create_app({"SECRET_KEY": "short", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'p.db'}", "STORAGE_DIR": str(tmp_path / "s")})
    app = create_app({"SECRET_KEY": "k" * 40, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'p.db'}", "STORAGE_DIR": str(tmp_path / "s")})
    assert app.config["SESSION_COOKIE_SECURE"] is True and app.config["HSTS_ENABLED"] is True


# ------------------------------------------------------------ CLI
def test_cli_create_admin_set_password_purge(app):
    runner = app.test_cli_runner()
    r = runner.invoke(args=["create-admin", "--email", "Boss@Example.com", "--name", "Boss", "--password", PASSWORD])
    assert r.exit_code == 0 and "created" in r.output
    boss = db.session.scalar(db.select(User).where(User.email == "boss@example.com"))
    assert boss.is_admin and boss.check_password(PASSWORD)
    r = runner.invoke(args=["create-admin", "--email", "x@example.com", "--name", "X", "--password", "weak"])
    assert r.exit_code != 0 and "Password" in r.output
    r = runner.invoke(args=["set-password", "--email", "boss@example.com", "--password", "An0ther-Good-Pass!"])
    assert r.exit_code == 0 and db.session.get(User, boss.id).check_password("An0ther-Good-Pass!")
    assert runner.invoke(args=["set-password", "--email", "ghost@example.com", "--password", PASSWORD]).exit_code != 0
    r = runner.invoke(args=["purge-expired"])
    assert r.exit_code == 0 and "Removed 0" in r.output


def test_migrations_build_schema_matching_models(tmp_path):
    """`flask db upgrade` must produce exactly the schema the models describe."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from flask_migrate import upgrade

    app = create_app({"TESTING": True, "SECRET_KEY": "k" * 40, "STORAGE_DIR": str(tmp_path / "s"),
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'mig.db'}"})
    with app.app_context():
        upgrade(directory="migrations")
        with db.engine.connect() as conn:
            assert compare_metadata(MigrationContext.configure(conn), db.metadata) == []
        db.engine.dispose()


def test_foreign_keys_enforced_on_sqlite(app, alice):
    from sqlalchemy.exc import IntegrityError
    from pdf_merger.web.models import Job
    db.session.add(Job(user_id=9999, operation="merge", status="done", input_names=[], params={}))
    with pytest.raises(IntegrityError):
        db.session.commit()
    db.session.rollback()
