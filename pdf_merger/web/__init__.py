"""Web application: accounts, job history, admin area on top of the pdf_merger library."""
from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path

from flask import Flask, jsonify, render_template, request
from flask_wtf.csrf import CSRFError
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import build_config
from .extensions import csrf, db, limiter, login_manager, migrate
from .security import add_security_headers

log = logging.getLogger(__name__)


def create_app(overrides: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    env_name = os.environ.get("APP_ENV", "development").lower()
    app.config.update(build_config(env_name))
    if overrides:
        app.config.update(overrides)

    logging.basicConfig(level=app.config["LOG_LEVEL"], format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if not app.config["SECRET_KEY"]:
        if app.config["APP_ENV"] == "production":
            raise RuntimeError("SECRET_KEY must be set in production (e.g. python -c \"import secrets;print(secrets.token_hex(32))\")")
        app.config["SECRET_KEY"] = secrets.token_hex(32)
        log.warning("SECRET_KEY not set: using a temporary key, sessions reset on every restart")
    elif app.config["APP_ENV"] == "production" and len(app.config["SECRET_KEY"]) < 32:
        raise RuntimeError("SECRET_KEY is too short (use at least 32 characters)")

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    if not app.config["SQLALCHEMY_DATABASE_URI"]:
        app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{Path(app.instance_path) / 'app.db'}"
    storage = Path(app.config["STORAGE_DIR"] or Path(app.instance_path) / "storage")
    storage.mkdir(parents=True, exist_ok=True)
    app.config["STORAGE_DIR"] = str(storage)

    if app.config["PROXY_HOPS"]:
        n = app.config["PROXY_HOPS"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n, x_proto=n, x_host=n)

    db.init_app(app)
    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
        from sqlalchemy import event
        from sqlalchemy.engine import Engine

        @event.listens_for(Engine, "connect")
        def _sqlite_fk(dbapi_conn, _record):  # SQLite ignores foreign keys unless asked
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    migrate.init_app(app, db, render_as_batch=True)
    csrf.init_app(app)
    limiter.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "error"
    login_manager.session_protection = "strong"

    from .models import User

    @login_manager.user_loader
    def load_user(user_id):
        user = db.session.get(User, int(user_id)) if str(user_id).isdigit() else None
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
        return dt.strftime("%Y-%m-%d %H:%M UTC") if dt else "-"

    def error_page(code, title, message):
        if request.path.startswith("/healthz"):
            return jsonify(error=title), code
        return render_template("error.html", code=code, title=title, message=message), code

    @app.errorhandler(CSRFError)
    def csrf_error(_):
        return error_page(400, "Session expired", "Your form expired or was not valid. Please go back, reload the page and try again.")

    app.register_error_handler(400, lambda e: error_page(400, "Bad request", "The request could not be understood."))
    app.register_error_handler(403, lambda e: error_page(403, "Not allowed", "You do not have permission to view this page."))
    app.register_error_handler(404, lambda e: error_page(404, "Page not found", "We could not find what you were looking for."))
    app.register_error_handler(413, lambda e: error_page(413, "Upload too large", f"Uploads can be at most {app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB in total."))
    app.register_error_handler(429, lambda e: error_page(429, "Too many requests", "Please wait a little and try again."))

    @app.errorhandler(500)
    def server_error(e):
        db.session.rollback()
        return error_page(500, "Something went wrong", "An unexpected error occurred. It has been logged; please try again.")

    return app
