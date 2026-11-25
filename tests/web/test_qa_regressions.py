"""Regression tests for defects found by the independent QA pass (see docs/QA_REPORT.md)."""
import re

import pytest
from sqlalchemy.exc import OperationalError

from pdf_merger.web.extensions import db
from pdf_merger.web.models import Job, LoginSession, utcnow
from pdf_merger.web.security import valid_email
from pdf_merger.web.services import display_name, friendly_error

from .conftest import PASSWORD, add_user, login, make_pdf_bytes, upload

A = ("a.pdf", make_pdf_bytes([200, 210, 220]))


def last_job():
    return db.session.scalars(db.select(Job).order_by(Job.id.desc())).first()


# ------------------------------------------------------------------ e-mail validation
@pytest.mark.parametrize("email", ["<svg/onload=alert(1)>@example.com", "a@example..com", ".a@example.com", "a.@example.com",
                                   "a..b@example.com", "a b@example.com", "a@b", "@example.com", "a@@example.com",
                                   "'; DROP TABLE users;--@example.com", "a@-"])
def test_bad_emails_rejected(email):
    assert not valid_email(email)


@pytest.mark.parametrize("email", ["a@example.com", "first.last+tag@sub.example.co.uk", "o'brien@example.ie", "user_1@exa-mple.org", "müller@beispiel.de", "名前@例え.jp"])
def test_good_emails_accepted(email):
    assert valid_email(email)


# ------------------------------------------------------------------ login form
def test_failed_login_keeps_the_email(client, alice):
    r = login(client, "alice@example.com", "wrong-password-1")
    assert 'value="alice@example.com"' in r.get_data(as_text=True)


# ------------------------------------------------------------------ friendly errors
def test_get_on_post_only_url_shows_branded_page(user_client):
    r = user_client.get("/logout")
    html = r.get_data(as_text=True)
    assert r.status_code == 405 and "cannot be opened this way" in html and "Werkzeug" not in html and "<h1>Method Not Allowed" not in html


def test_database_outage_shows_branded_503_without_database(user_client, monkeypatch):
    monkeypatch.setattr("pdf_merger.web.main.user_storage_used", lambda uid: (_ for _ in ()).throw(OperationalError("x", {}, Exception("down"))))
    r = user_client.get("/")
    html = r.get_data(as_text=True)
    assert r.status_code == 503 and r.headers["Retry-After"] == "30"
    assert "Temporarily unavailable" in html and "OperationalError" not in html and "Traceback" not in html and "connection refused" not in html


def test_error_page_has_plain_fallback_when_templates_fail(user_client, monkeypatch):
    monkeypatch.setattr("pdf_merger.web.render_template", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no templates")))
    r = user_client.get("/nope")
    assert r.status_code == 404 and "Page not found" in r.get_data(as_text=True)


def test_engine_tests_connections_before_use(app):
    assert db.engine.pool._pre_ping is True


# ------------------------------------------------------------------ sessions that really end
def test_copied_cookie_stops_working_after_logout(app, alice):
    c = app.test_client()
    login(c)
    cookie = c.get_cookie("session")
    assert c.get("/jobs").status_code == 200
    c.post("/logout")
    thief = app.test_client()
    thief.set_cookie("session", cookie.value)
    assert thief.get("/jobs").status_code == 302
    assert db.session.scalars(db.select(LoginSession)).all() == []


def test_password_change_signs_out_other_devices_but_not_this_one(app, alice):
    here, other = app.test_client(), app.test_client()
    login(here); login(other)
    assert other.get("/jobs").status_code == 200
    here.post("/account", data={"current": PASSWORD, "new": "N3w-Passw0rd-xyz", "confirm": "N3w-Passw0rd-xyz"})
    assert other.get("/jobs").status_code == 302
    assert here.get("/jobs").status_code == 200


def test_new_password_must_differ(user_client):
    r = user_client.post("/account", data={"current": PASSWORD, "new": PASSWORD, "confirm": PASSWORD})
    assert "must be different" in r.get_data(as_text=True)


def test_disabling_a_user_ends_all_their_sessions(app, admin_client, alice):
    c = app.test_client(); login(c)
    admin_client.post(f"/admin/users/{alice.id}/active", data={"active": "0"})
    assert db.session.scalars(db.select(LoginSession).where(LoginSession.user_id == alice.id)).all() == []
    assert c.get("/jobs").status_code == 302


def test_idle_session_expires_on_the_server(app, alice):
    from datetime import timedelta
    c = app.test_client(); login(c)
    row = db.session.scalars(db.select(LoginSession)).one()
    row.last_seen_at = utcnow() - app.config["PERMANENT_SESSION_LIFETIME"] - timedelta(minutes=1)
    db.session.commit()
    assert c.get("/jobs").status_code == 302
    assert db.session.scalars(db.select(LoginSession)).all() == []


def test_cli_set_password_and_purge_end_sessions(app, alice):
    from datetime import timedelta
    c = app.test_client(); login(c)
    r = app.test_cli_runner().invoke(args=["set-password", "--email", "alice@example.com", "--password", "An0ther-Good-Pass!"])
    assert r.exit_code == 0 and c.get("/jobs").status_code == 302
    login(c, password="An0ther-Good-Pass!")
    row = db.session.scalars(db.select(LoginSession)).one()
    row.last_seen_at = utcnow() - timedelta(days=3); db.session.commit()
    app.test_cli_runner().invoke(args=["purge-expired"])
    assert db.session.scalars(db.select(LoginSession)).all() == []


def test_users_have_independent_sessions(app, alice):
    add_user("bob@example.com", "Bob")
    a, b = app.test_client(), app.test_client()
    login(a); login(b, "bob@example.com")
    a.post("/logout")
    assert b.get("/jobs").status_code == 200


# ------------------------------------------------------------------ file names
@pytest.mark.parametrize("raw,expected", [
    ("تقرير.pdf", "تقرير.pdf"), ("文件资料.pdf", "文件资料.pdf"), ("résumé final.pdf", "résumé final.pdf"), ("📄 plan.pdf", "📄 plan.pdf"),
    ("../../etc/passwd.pdf", "passwd.pdf"), ("C:\\Users\\me\\scan.pdf", "scan.pdf"), ("a\r\nSet-Cookie: x=1.pdf", "aSet-Cookie_ x=1.pdf"),
    ("invoice\u202efdp.exe", "invoicefdp.exe"), ('a";b.pdf', "a__b.pdf"), ("", "document.pdf"), ("   ", "document.pdf"), ("...", "document.pdf"),
])
def test_display_name(raw, expected):
    assert display_name(raw) == expected


def test_display_name_shortens_but_keeps_extension():
    n = display_name("x" * 400 + ".pdf")
    assert len(n) <= 120 and n.endswith(".pdf")


def test_non_latin_names_survive_upload_and_download(user_client):
    upload(user_client, "extract", [("تقرير.pdf", A[1])], {"pages": "1"})
    j = last_job()
    assert j.input_names == ["تقرير.pdf"] and j.output_name == "تقرير_extract.pdf"
    r = user_client.get(f"/jobs/{j.id}/download")
    cd = r.headers["Content-Disposition"]
    assert r.status_code == 200 and "filename*=UTF-8''" in cd and "\n" not in cd and "\r" not in cd
    assert "تقرير" in user_client.get(f"/jobs/{j.id}").get_data(as_text=True)


def test_very_long_file_name_cannot_overflow_database_columns(user_client):
    upload(user_client, "extract", [("y" * 400 + ".pdf", A[1])], {"pages": "1"})
    j = last_job()
    assert j.status == "done" and len(j.output_name) <= 255


# ------------------------------------------------------------------ URLs
@pytest.mark.parametrize("url", ["/jobs/99999999999999999999", "/jobs/99999999999999999999/download", "/jobs/2147483648", "/jobs/0", "/jobs/-1", "/jobs/abc"])
def test_out_of_range_ids_are_404_not_500(user_client, url):
    assert user_client.get(url).status_code == 404


@pytest.mark.parametrize("url", ["/jobs?page=99999999999999999999", "/jobs?page=-3", "/jobs?page=0", "/jobs?page=1e9"])
def test_absurd_page_numbers_are_fine(user_client, url):
    assert user_client.get(url).status_code == 200


def test_admin_huge_ids_and_pages(admin_client):
    for p in ["/admin/users/99999999999999999999/active", "/admin/users/99999999999999999999/role", "/admin/users/99999999999999999999/unlock"]:
        assert admin_client.post(p, data={"active": "0", "role": "user"}).status_code == 404
    for p in ["/admin/users?page=99999999999999999999", "/admin/activity?page=99999999999999999999"]:
        assert admin_client.get(p).status_code == 200


def test_trailing_slashes_and_favicon(user_client, client):
    for p in ["/jobs/", "/account/", "/new/merge/"]:
        assert user_client.get(p).status_code in (200, 301, 308, 404), p
    r = client.get("/favicon.ico")
    assert r.status_code == 301 and r.headers["Location"].endswith("/static/favicon.svg")
    assert client.get("/static/favicon.svg").status_code == 200
    assert 'rel="icon"' in client.get("/login").get_data(as_text=True)


# ------------------------------------------------------------------ messages a first-time user can act on
def test_encrypted_pdf_message_says_where_to_type_the_password(user_client):
    upload(user_client, "extract", [("secret.pdf", make_pdf_bytes([100], password="pw-1234"))], {"pages": "1"})
    err = last_job().error
    assert "‘secret.pdf’" in err and "Password-protected file?" in err and "in_001" not in err
    upload(user_client, "extract", [("secret.pdf", make_pdf_bytes([100], password="pw-1234"))], {"pages": "1", "password": "wrong"})
    assert "does not open" in last_job().error and "in_001" not in last_job().error


def test_damaged_pdf_message_names_the_real_file_and_hides_internals(user_client):
    upload(user_client, "extract", [("broken.pdf", make_pdf_bytes([100, 100])[:150])], {"pages": "1"})
    err = last_job().error
    assert "broken.pdf" in err and "damaged" in err and "in_001" not in err and "Stream" not in err


@pytest.mark.parametrize("spec,fragment", [("0", "start at 1"), ("3-1", "backwards"), ("a", "Invalid"), ("9", "does not exist")])
def test_page_list_errors_include_an_example(user_client, spec, fragment):
    upload(user_client, "extract", [A], {"pages": spec})
    assert fragment in last_job().error and "1-3,7" in last_job().error


def test_friendly_error_unit():
    assert friendly_error("in_002.pdf is password protected (a password is required)", {"in_002.pdf": "b.pdf"}).startswith("‘b.pdf’ is password protected")
    assert friendly_error("something odd", {}) == "Something odd."


def test_failed_job_page_offers_try_again_and_success_page_offers_another(user_client):
    upload(user_client, "extract", [A], {"pages": "9"})
    page = user_client.get(f"/jobs/{last_job().id}").get_data(as_text=True)
    assert "Try again" in page and 'href="/new/extract"' in page and "did not work" in page
    upload(user_client, "extract", [A], {"pages": "1"})
    assert "Do another extract" in user_client.get(f"/jobs/{last_job().id}").get_data(as_text=True)


def test_vanished_result_file_is_explained_not_offered(user_client):
    from pdf_merger.web.services import stored_path
    upload(user_client, "extract", [A], {"pages": "1"})
    j = last_job(); stored_path(j).unlink()
    page = user_client.get(f"/jobs/{j.id}").get_data(as_text=True)
    assert "no longer available" in page and "/download" not in page and "Run it again" in page


def test_validation_error_reminds_user_to_choose_the_file_again(user_client):
    r = upload(user_client, "split", [A], {"every": "0"})
    html = r.get_data(as_text=True)
    assert r.status_code == 400 and "choose your file again" in html and 'value="0"' in html


# ------------------------------------------------------------------ times
def test_times_are_rendered_for_local_conversion(user_client):
    upload(user_client, "extract", [A], {"pages": "1"})
    html = user_client.get("/jobs").get_data(as_text=True)
    assert re.search(r'<time datetime="\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ" data-local>\d{4}-\d\d-\d\d \d\d:\d\d UTC</time>', html)


def test_csrf_failure_during_database_outage_is_503_not_500(app, user_client, monkeypatch):
    from pdf_merger.web import sessions
    app.config["WTF_CSRF_ENABLED"] = True
    calls = []
    monkeypatch.setattr(sessions, "is_valid", lambda uid: calls.append(uid) or (_ for _ in ()).throw(OperationalError("x", {}, Exception("down"))))
    from flask import g
    g.pop("_login_user", None)  # the shared test app context would otherwise keep the user cached
    r = user_client.post("/logout", data={"csrf_token": "bad"})
    assert r.status_code == 503 and "Temporarily unavailable" in r.get_data(as_text=True)
    assert calls
