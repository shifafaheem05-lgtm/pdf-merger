import pytest
from pdf_merger.web.extensions import db
from pdf_merger.web.models import ActivityLog, User, utcnow
from datetime import timedelta

from .conftest import PASSWORD, add_user, login


def register(client, **over):
    data = {"name": "Bob", "email": "bob@example.com", "password": PASSWORD, "confirm": PASSWORD}
    data.update(over)
    return client.post("/register", data=data)


def test_pages_require_login(client):
    for url in ["/", "/jobs", "/new/merge", "/account", "/admin/", "/jobs/1"]:
        r = client.get(url)
        assert r.status_code == 302 and "/login" in r.headers["Location"], url


def test_register_and_login_flow(client, app):
    assert register(client).status_code == 302
    assert db.session.scalar(db.select(User).where(User.email == "bob@example.com")).role == "user"
    assert login(client, "bob@example.com").status_code == 302
    assert client.get("/").status_code == 200


@pytest.mark.parametrize("password,fragment", [
    ("short1!", "at least"), ("onlyletterspassword", "mix letters"), ("12345678901234", "mix letters"),
    ("password1", "at least"), ("a" * 129 + "1", "at most"),
])
def test_weak_passwords_rejected(client, password, fragment):
    r = register(client, password=password, confirm=password)
    assert r.status_code == 400 and fragment in r.get_data(as_text=True)


def test_register_validation(client, alice):
    assert register(client, confirm="different").status_code == 400
    assert register(client, email="not-an-email").status_code == 400
    assert register(client, name="   ").status_code == 400
    r = register(client, email="ALICE@example.com")  # duplicate, case-insensitive
    assert r.status_code == 400 and "already exists" in r.get_data(as_text=True)


def test_registration_can_be_disabled(app, client):
    app.config["ALLOW_REGISTRATION"] = False
    assert client.get("/register").status_code == 404


def test_login_wrong_password_and_unknown_user_give_same_message(client, alice):
    a = login(client, "alice@example.com", "wrong-password-1").get_data(as_text=True)
    b = login(client, "nobody@example.com", "wrong-password-1").get_data(as_text=True)
    assert "Invalid email or password" in a and "Invalid email or password" in b


def test_lockout_after_repeated_failures(client, alice, app):
    for _ in range(app.config["LOGIN_MAX_ATTEMPTS"]):
        login(client, password="wrong-password-1")
    assert db.session.get(User, alice.id).is_locked()
    r = login(client)  # correct password, but locked
    assert r.status_code == 200 and "locked" in r.get_data(as_text=True)
    db.session.get(User, alice.id).locked_until = utcnow() - timedelta(seconds=1)
    db.session.commit()
    assert login(client).status_code == 302


def test_disabled_user_cannot_login_and_is_signed_out(app, client, alice):
    assert login(client).status_code == 302
    assert client.get("/").status_code == 200
    db.session.get(User, alice.id).active = False
    db.session.commit()
    assert client.get("/").status_code == 302  # session no longer valid
    r = login(client)
    assert r.status_code == 200 and "disabled" in r.get_data(as_text=True)


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example", "/\\evil.example", "javascript:alert(1)"])
def test_open_redirect_blocked(client, alice, target):
    r = client.post("/login?next=" + target, data={"email": "alice@example.com", "password": PASSWORD})
    assert r.status_code == 302 and r.headers["Location"] in ("/", "http://localhost/")


def test_safe_next_is_followed(client, alice):
    r = client.post("/login?next=/jobs", data={"email": "alice@example.com", "password": PASSWORD})
    assert r.headers["Location"].endswith("/jobs")


def test_logout_requires_post_and_ends_session(user_client):
    assert user_client.get("/logout").status_code == 405
    assert user_client.post("/logout").status_code == 302
    assert user_client.get("/").status_code == 302


def test_change_password(user_client, alice, app):
    r = user_client.post("/account", data={"current": "bad", "new": "N3w-Passw0rd-xyz", "confirm": "N3w-Passw0rd-xyz"})
    assert "incorrect" in r.get_data(as_text=True)
    user_client.post("/account", data={"current": PASSWORD, "new": "weak", "confirm": "weak"})
    assert db.session.get(User, alice.id).check_password(PASSWORD)
    user_client.post("/account", data={"current": PASSWORD, "new": "N3w-Passw0rd-xyz", "confirm": "N3w-Passw0rd-xyz"})
    assert db.session.get(User, alice.id).check_password("N3w-Passw0rd-xyz")


def test_password_is_hashed_not_stored(alice):
    assert PASSWORD not in alice.password_hash and alice.password_hash.startswith(("scrypt:", "pbkdf2:"))


def test_auth_events_are_logged(client, alice):
    login(client, password="wrong-password-1")
    login(client)
    actions = [a.action for a in db.session.scalars(db.select(ActivityLog)).all()]
    assert "login_failed" in actions and "login" in actions


def test_login_is_rate_limited(tmp_path):
    from pdf_merger.web import create_app
    app = create_app({
        "TESTING": True, "SECRET_KEY": "k" * 40, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'rl.db'}",
        "STORAGE_DIR": str(tmp_path / "s"), "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": True,
        "LOGIN_MAX_ATTEMPTS": 1000,
    })
    with app.app_context():
        db.create_all()
        c = app.test_client()
        codes = [c.post("/login", data={"email": "x@example.com", "password": "bad-password-1"}).status_code for _ in range(12)]
        assert codes[:10] == [200] * 10 and 429 in codes[10:]
        assert b"Too many requests" in c.post("/login", data={}).data
        db.session.remove(); db.engine.dispose()
