"""Web application: accounts, job history, admin area on top of the pdf_merger library."""
from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request
from markupsafe import Markup
from sqlalchemy.exc import InterfaceError, OperationalError
from werkzeug.exceptions import HTTPException
from flask_wtf.csrf import CSRFError
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import build_config
from .extensions import csrf, db, limiter, login_manager, migrate
from .security import add_security_headers

log = logging.getLogger(__name__)


_pragmas_registered = False


def _register_sqlite_pragmas() -> None:
    """Per-connection SQLite settings. The hook only touches real SQLite connections, so it is
    harmless when another database (PostgreSQL) is in use."""
    global _pragmas_registered
    if _pragmas_registered:
        return
    import sqlite3

    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    @event.listens_for(Engine, "connect")
    def _on_connect(dbapi_conn, _record):
        if not isinstance(dbapi_conn, sqlite3.Connection):
            return
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")   # SQLite ignores foreign keys unless asked
        cur.execute("PRAGMA busy_timeout=5000")  # wait instead of failing with 'database is locked'
        cur.execute("PRAGMA journal_mode=WAL")   # readers do not block the writer (several workers)
        cur.close()

    _pragmas_registered = True


def create_app(overrides: dict | None = None) -> Flask:
    app = Flask(__name__, instance_path=os.environ.get("INSTANCE_PATH") or None, instance_relative_config=True)
    env_name = os.environ.get("APP_ENV", "development").lower()
    app.config.update(build_config(env_name))
    if overrides:
        app.config.update(overrides)

    logging.basicConfig(level=app.config["LOG_LEVEL"], format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    except OSError:  # fine when DATABASE_URL, STORAGE_DIR and SECRET_KEY are all set explicitly
        log.warning("instance folder %s is not writable", app.instance_path)
    if not app.config["SECRET_KEY"]:
        if app.config["APP_ENV"] == "production":
            raise RuntimeError("SECRET_KEY must be set in production (e.g. python -c \"import secrets;print(secrets.token_hex(32))\")")
        # Development convenience: keep one generated key on disk so that several workers and
        # restarts share it (a per-process key would randomly log users out / break CSRF tokens).
        key_file = Path(app.instance_path) / "dev_secret_key"
        if not key_file.exists():
            key_file.write_text(secrets.token_hex(32))
            key_file.chmod(0o600)
        app.config["SECRET_KEY"] = key_file.read_text().strip()
        log.warning("SECRET_KEY not set: using the development key in %s (set SECRET_KEY for real use)", key_file)
    elif app.config["APP_ENV"] == "production" and len(app.config["SECRET_KEY"]) < 32:
        raise RuntimeError("SECRET_KEY is too short (use at least 32 characters)")

    if not app.config["SQLALCHEMY_DATABASE_URI"]:
        app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{Path(app.instance_path) / 'app.db'}"
    storage = Path(app.config["STORAGE_DIR"] or Path(app.instance_path) / "storage")
    storage.mkdir(parents=True, exist_ok=True)
    app.config["STORAGE_DIR"] = str(storage)

    if app.config["PROXY_HOPS"]:
        n = app.config["PROXY_HOPS"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n, x_proto=n, x_host=n)

    if (app.config["APP_ENV"] == "production" and app.config["RATELIMIT_ENABLED"]
            and app.config["RATELIMIT_STORAGE_URI"].startswith("memory://")):
        log.warning("Rate limits are kept in memory per worker process, so each gunicorn worker allows its "
                    "own quota. Set RATELIMIT_STORAGE_URI=redis://... to share them between workers.")

    db.init_app(app)
    _register_sqlite_pragmas()
    migrate.init_app(app, db, render_as_batch=True)
    csrf.init_app(app)
    limiter.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "info"
    # "basic" (not "strong"): "strong" signs people out whenever their IP changes, e.g. when a phone
    # switches between Wi-Fi and mobile data in the middle of a job. Cookies are HttpOnly/SameSite.
    login_manager.session_protection = "basic"

    from . import sessions
    from .models import User

    @login_manager.user_loader
    def load_user(user_id):
        if not str(user_id).isdigit() or int(user_id) > 2**31 - 1:
            return None
        if not sessions.is_valid(int(user_id)):  # logged out / password changed / expired elsewhere
            return None
        user = db.session.get(User, int(user_id))
        return user if user and user.active else None  # disabled accounts are signed out at once

    from . import admin, auth, cli, main
    app.register_blueprint(auth.bp)
    app.register_blueprint(main.bp)
    app.register_blueprint(admin.bp)
    cli.register(app)
    app.after_request(add_security_headers)

    @app.template_filter("filesize")
    def filesize(n):
        n = float(n or 0)
        for unit in ("B", "KB", "MB", "GB"):
            if n < 1024 or unit == "GB":
                return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            n /= 1024

    @app.template_filter("when")
    def when(dt):
        """UTC text that a small script (app.js) shows in the visitor's own time zone."""
        if not dt:
            return "-"
        return Markup('<time datetime="{}Z" data-local>{}</time>').format(
            dt.strftime("%Y-%m-%dT%H:%M:%S"), dt.strftime("%Y-%m-%d %H:%M UTC"))

    _PLAIN = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
              "<title>{title}</title><body style='font:16px system-ui;max-width:32rem;margin:15vh auto;padding:0 1rem'>"
              "<h1>{title}</h1><p>{message}</p><p><a href='/'>Back to the start page</a></p>")

    def error_page(code, title, message):
        if request.path.startswith("/healthz"):
            return jsonify(error=title), code
        # Server-side problems use a page that needs no database (the database may be the problem).
        template = "error_standalone.html" if code >= 500 else "error.html"
        try:
            body = render_template(template, code=code, title=title, message=message)
        except Exception:
            log.exception("could not render the error page")
            body = _PLAIN.format(title=title, message=message)
        response = Response(body, status=code, mimetype="text/html")
        if code == 503:
            response.headers["Retry-After"] = "30"
        return response

    @app.errorhandler(CSRFError)
    def csrf_error(exc):
        from flask import flash, redirect, url_for
        # The reason matters when a reverse proxy is misconfigured (wrong Host / X-Forwarded-Proto).
        log.warning("CSRF check failed on %s %s: %s", request.method, request.path, exc.description)
        from flask_login import current_user
        try:
            signed_in = current_user.is_authenticated
        except (OperationalError, InterfaceError) as exc:  # looking the user up needs the database
            return database_unavailable(exc)
        if not signed_in:  # typically: the session expired while a page stayed open
            flash("Your session expired. Please sign in again.", "info")
            return redirect(url_for("auth.login"))
        return error_page(400, "Session expired", "Your form expired or was not valid. Please go back, reload the page and try again.")

    app.register_error_handler(400, lambda e: error_page(400, "Bad request", "The request could not be understood."))
    app.register_error_handler(403, lambda e: error_page(403, "Not allowed", "You do not have permission to view this page."))
    app.register_error_handler(404, lambda e: error_page(404, "Page not found", "We could not find what you were looking for."))
    app.register_error_handler(413, lambda e: error_page(413, "Upload too large", f"Uploads can be at most {app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB in total."))
    app.register_error_handler(429, lambda e: error_page(429, "Too many requests", "Please wait a little and try again."))

    _TEXTS = {
        405: ("This page cannot be opened this way", "This address is used by a button or form in the app, so typing it in does not work. Go back to the start page and use the buttons there."),
        408: ("The request took too long", "Please try again."),
        414: ("Address too long", "The web address you used is too long."),
        431: ("Request too large", "Please clear your cookies for this site and try again."),
    }

    @app.errorhandler(HTTPException)
    def http_error(e):
        code = e.code or 500
        title, message = _TEXTS.get(code, (e.name, "Something went wrong with this request."))
        return error_page(code, title, message)

    @app.errorhandler(OperationalError)
    @app.errorhandler(InterfaceError)
    def database_unavailable(e):
        log.error("database unavailable: %s", e)
        try:
            db.session.rollback()
        except Exception:
            pass
        return error_page(503, "Temporarily unavailable", "We cannot reach our database right now. Nothing you did has been lost. Please try again in a minute.")

    @app.errorhandler(500)
    def server_error(e):
        try:
            db.session.rollback()
        except Exception:
            pass
        return error_page(500, "Something went wrong", "An unexpected error occurred. It has been logged; please try again.")

    return app
