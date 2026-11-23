"""Regression tests for issues found during the production-readiness audit."""
import os
import re

import pytest

from pdf_merger.web import create_app
from pdf_merger.web.extensions import db
from pdf_merger.web.models import Job, User

from .conftest import PASSWORD, add_user, login, make_pdf_bytes, upload

A = ("a.pdf", make_pdf_bytes([200, 210, 220]))


def test_admin_chart_counts_todays_jobs(admin_client):
    """The 7-day chart must show real counts on every database (PostgreSQL returns date objects)."""
    upload(admin_client, "extract", [A], {"pages": "1"})
    upload(admin_client, "extract", [A], {"pages": "2"})
    html = admin_client.get("/admin/").get_data(as_text=True)
    chart = html.split("Jobs, last 7 days")[1].split("</section>")[0]
    values = [int(v) for v in re.findall(r'<meter[^>]*value="(\d+)"', chart)]
    assert len(values) == 7 and values[-1] == 2 and sum(values) == 2


def test_migrations_apply_on_configured_database(tmp_path):
    """`flask db upgrade` works and matches the models on the database under test (SQLite or PostgreSQL)."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from flask_migrate import downgrade, upgrade

    uri = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'm.db'}"
    app = create_app({"TESTING": True, "SECRET_KEY": "k" * 40, "SQLALCHEMY_DATABASE_URI": uri,
                      "STORAGE_DIR": str(tmp_path / "s")})
    with app.app_context():
        db.drop_all()
        db.session.execute(db.text("DROP TABLE IF EXISTS alembic_version"))
        db.session.commit()
        upgrade(directory="migrations")
        with db.engine.connect() as conn:
            assert compare_metadata(MigrationContext.configure(conn), db.metadata) == []
        downgrade(directory="migrations", revision="base")
        db.session.execute(db.text("DROP TABLE IF EXISTS alembic_version"))
        db.session.commit()
        db.session.remove()
        db.engine.dispose()


@pytest.mark.parametrize("field", ["name", "email"])
def test_registration_rejects_control_characters(client, field):
    data = {"name": "Bob", "email": "bob@example.com", "password": PASSWORD, "confirm": PASSWORD}
    data[field] = data[field][:1] + "\x00" + data[field][1:]
    assert client.post("/register", data=data).status_code == 400
    assert db.session.scalars(db.select(User)).all() == []


def test_null_bytes_in_inputs_never_cause_server_errors(user_client):
    for url in ["/jobs?q=a%00b", "/jobs?op=%00&status=%00&sort=%00", "/jobs?page=%00"]:
        assert user_client.get(url).status_code == 200, url
    r = upload(user_client, "extract", [A], {"pages": "1\x00"})
    assert r.status_code in (302, 400)
    r = upload(user_client, "extract", [A], {"pages": "1", "password": "pw\x00x"})
    assert r.status_code in (302, 400)


def test_admin_filters_survive_null_bytes(admin_client):
    for url in ["/admin/users?q=%00", "/admin/activity?q=%00&action=%00"]:
        assert admin_client.get(url).status_code == 200, url


# ------------------------------------------------------------------ batch 2: robustness & UX
def only_job():
    return db.session.scalars(db.select(Job)).one()


def test_failed_job_is_explained_once(user_client):
    r = upload(user_client, "extract", [A], {"pages": "99"}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert html.count("does not exist") == 1  # not flashed AND shown on the page


def test_expired_result_cannot_be_downloaded_even_before_purge(user_client):
    from datetime import timedelta
    from pdf_merger.web.models import utcnow
    upload(user_client, "extract", [A], {"pages": "1"})
    j = only_job()
    j.expires_at = utcnow() - timedelta(minutes=1)
    db.session.commit()
    assert not j.available
    r = user_client.get(f"/jobs/{j.id}/download")
    assert r.status_code == 302 and "/jobs/" in r.headers["Location"]
    assert "expired" in user_client.get(f"/jobs/{j.id}").get_data(as_text=True)


def test_new_job_purges_users_expired_results_and_frees_quota(user_client, app):
    from datetime import timedelta
    from pdf_merger.web.models import utcnow
    from pdf_merger.web.services import stored_path
    app.config["USER_QUOTA_MB"] = 1
    upload(user_client, "extract", [A], {"pages": "1"})
    old = only_job()
    old_path = stored_path(old)
    old.output_size = 1024 * 1024  # quota is now full ...
    old.expires_at = utcnow() - timedelta(days=1)  # ... but this result has expired
    db.session.commit()
    r = upload(user_client, "extract", [A], {"pages": "2"})
    assert r.status_code == 302, "expired data must not block a new job"
    assert not old_path.exists() and db.session.get(Job, old.id).stored_name is None


def test_purge_command_trims_old_activity_log(app, alice):
    from datetime import timedelta
    from pdf_merger.web.models import ActivityLog, utcnow
    app.config["ACTIVITY_RETENTION_DAYS"] = 30
    db.session.add(ActivityLog(action="ancient", actor="x", created_at=utcnow() - timedelta(days=40)))
    db.session.add(ActivityLog(action="recent", actor="x"))
    db.session.commit()
    assert app.test_cli_runner().invoke(args=["purge-expired"]).exit_code == 0
    actions = {a.action for a in db.session.scalars(db.select(ActivityLog))}
    assert "ancient" not in actions and "recent" in actions


def test_download_is_not_cacheable_by_shared_caches(user_client):
    upload(user_client, "extract", [A], {"pages": "1"})
    r = user_client.get(f"/jobs/{only_job().id}/download")
    assert r.status_code == 200 and "no-store" in r.headers["Cache-Control"] and "private" in r.headers["Cache-Control"]


def test_logout_with_stale_form_goes_to_login_not_error_page(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "k" * 40, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'c.db'}",
                      "STORAGE_DIR": str(tmp_path / "s"), "RATELIMIT_ENABLED": False})
    with app.app_context():
        db.create_all()
        r = app.test_client().post("/logout")  # no session, no token: what an expired page sends
        assert r.status_code == 302 and "/login" in r.headers["Location"]
        db.session.remove(); db.engine.dispose()


def test_development_secret_key_is_stable_across_restarts(tmp_path, monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("INSTANCE_PATH", str(tmp_path / "inst"))
    keys = []
    for _ in range(2):
        a = create_app({"SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'k.db'}", "STORAGE_DIR": str(tmp_path / "s")})
        keys.append(a.config["SECRET_KEY"])
    assert keys[0] == keys[1] and len(keys[0]) >= 32
    assert oct((tmp_path / "inst" / "dev_secret_key").stat().st_mode & 0o777) == "0o600"


def test_duplicate_registration_race_is_handled(client, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    real_flush = Session.flush

    def flaky(self, *a, **k):
        if any(isinstance(o, User) for o in self.new):  # the explicit flush that inserts the new user
            raise IntegrityError("INSERT", {}, Exception("duplicate"))
        return real_flush(self, *a, **k)

    monkeypatch.setattr(Session, "flush", flaky)
    r = client.post("/register", data={"name": "Bob", "email": "bob@example.com", "password": PASSWORD, "confirm": PASSWORD})
    assert r.status_code == 400 and b"already exists" in r.data


def test_commit_failure_leaves_no_orphan_file(user_client, app, monkeypatch):
    from pathlib import Path
    from sqlalchemy.orm import Session
    real_commit = Session.commit
    calls = {"n": 0}

    def failing(self):
        calls["n"] += 1
        if calls["n"] == 1:  # the commit that saves the job row
            raise RuntimeError("database went away")
        return real_commit(self)

    monkeypatch.setattr(Session, "commit", failing)
    user_client.application.config["PROPAGATE_EXCEPTIONS"] = False
    r = upload(user_client, "extract", [A], {"pages": "1"})
    assert r.status_code == 500 and b"Something went wrong" in r.data
    monkeypatch.undo()
    leftovers = [p for p in Path(app.config["STORAGE_DIR"]).rglob("*") if p.is_file()]
    assert leftovers == [], leftovers


def test_jobs_per_hour_limit_applies(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "k" * 40, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'j.db'}",
                      "STORAGE_DIR": str(tmp_path / "s"), "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": True, "JOBS_PER_HOUR": 2})
    with app.app_context():
        db.create_all()
        add_user()
        c = app.test_client()
        login(c)
        codes = [upload(c, "extract", [A], {"pages": "1"}).status_code for _ in range(4)]
        assert codes[:2] == [302, 302] and 429 in codes[2:]
        db.session.remove(); db.engine.dispose()


def test_tables_have_mobile_labels_and_job_params_are_readable(user_client):
    upload(user_client, "split", [A], {"every": "2"})
    jobs = user_client.get("/jobs").get_data(as_text=True)
    assert 'class="stack"' in jobs and 'data-label="Status"' in jobs
    detail = user_client.get(f"/jobs/{only_job().id}").get_data(as_text=True)
    assert "Pages per part" in detail and "<dt>Every</dt>" not in detail
    upload(user_client, "merge", [A, A], {"bookmarks": "on"})
    merged = user_client.get("/jobs/2").get_data(as_text=True)
    assert "Bookmarks" in merged and ">True<" not in merged
