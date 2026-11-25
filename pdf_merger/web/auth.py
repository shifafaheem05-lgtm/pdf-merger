from __future__ import annotations

from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from . import sessions
from .audit import log_activity
from .extensions import db, limiter
from .models import User, utcnow
from .security import clean_text, has_control_chars, is_safe_next, normalize_email, password_problem, valid_email
from flask_limiter.util import get_remote_address

bp = Blueprint("auth", __name__)

# Hashed once at import so that unknown e-mails cost the same time as known ones.
_DUMMY_HASH = generate_password_hash("not-a-real-password")
_GENERIC_FAIL = "Invalid email or password, or the account is temporarily locked."


def _after_login_target():
    target = request.args.get("next") or request.form.get("next")
    return target if is_safe_next(target) else url_for("main.index")


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"], key_func=get_remote_address)
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))
    if request.method == "POST":
        email = normalize_email(request.form.get("email"))
        password = request.form.get("password") or ""
        if has_control_chars(email):
            email = ""
        user = db.session.scalar(db.select(User).where(User.email == email)) if email else None
        cfg = current_app.config

        if user is None:
            check_password_hash(_DUMMY_HASH, password)  # equalise timing
            log_activity("login_failed", "unknown account", actor=email[:254])
            db.session.commit()
            flash(_GENERIC_FAIL, "error")
        elif user.is_locked():
            log_activity("login_blocked", "account locked", user=user)
            db.session.commit()
            flash(_GENERIC_FAIL, "error")
        elif not user.check_password(password):
            user.failed_logins += 1
            if user.failed_logins >= cfg["LOGIN_MAX_ATTEMPTS"]:
                user.locked_until = utcnow() + timedelta(minutes=cfg["LOCKOUT_MINUTES"])
                user.failed_logins = 0
                log_activity("account_locked", f"too many failed logins ({cfg['LOCKOUT_MINUTES']} min)", user=user)
            log_activity("login_failed", "wrong password", user=user)
            db.session.commit()
            flash(_GENERIC_FAIL, "error")
        elif not user.active:
            log_activity("login_blocked", "account disabled", user=user)
            db.session.commit()
            flash("This account has been disabled. Please contact an administrator.", "error")
        else:
            user.failed_logins, user.locked_until, user.last_login_at = 0, None, utcnow()
            session.clear()  # prevent session fixation
            login_user(user)
            session.permanent = True
            sessions.start(user)  # server-side record: this is what lets logout really log out
            log_activity("login", "", user=user)
            db.session.commit()
            return redirect(_after_login_target())
    return render_template("auth/login.html", next=request.args.get("next", ""),
                           email=clean_text(request.form.get("email"), 254) if request.method == "POST" else "")


@bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"], key_func=get_remote_address)
def register():
    if not current_app.config["ALLOW_REGISTRATION"]:
        abort(404)
    if current_user.is_authenticated:
        return redirect(url_for("main.index"))
    if request.method == "POST":
        email = normalize_email(request.form.get("email"))
        name = " ".join((request.form.get("name") or "").split())
        password = request.form.get("password") or ""
        error = None
        if not name or len(name) > 80 or has_control_chars(name):
            error = "Please enter your name (up to 80 characters, no control characters)."
        elif not valid_email(email):
            error = "Please enter a valid email address."
        elif password != request.form.get("confirm"):
            error = "The two passwords do not match."
        else:
            error = password_problem(password, email, name)
        if not error and db.session.scalar(db.select(User.id).where(User.email == email)):
            error = "An account with this email already exists."
        if error:
            flash(error, "error")
            return render_template("auth/register.html", email=email, name=name), 400
        user = User(email=email, name=name, role="user")
        user.set_password(password)
        db.session.add(user)
        try:
            db.session.flush()
        except IntegrityError:  # two sign-ups with the same address at the same moment
            db.session.rollback()
            flash("An account with this email already exists.", "error")
            return render_template("auth/register.html", email=email, name=name), 400
        log_activity("register", "", user=user)
        db.session.commit()
        flash("Account created. You can sign in now.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/register.html", email="", name="")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    log_activity("logout", "")
    sessions.end_current()
    db.session.commit()
    logout_user()
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("auth.login"))


@bp.route("/account", methods=["GET", "POST"])
@login_required
@limiter.limit("10 per hour", methods=["POST"])
def account():
    if request.method == "POST":
        current = request.form.get("current") or ""
        new = request.form.get("new") or ""
        if not current_user.check_password(current):
            flash("Your current password is incorrect.", "error")
        elif new != request.form.get("confirm"):
            flash("The two new passwords do not match.", "error")
        elif new == current:
            flash("Your new password must be different from the current one.", "error")
        elif (problem := password_problem(new, current_user.email, current_user.name)):
            flash(problem, "error")
        else:
            current_user.set_password(new)
            sessions.end_others(current_user.id)  # other devices must sign in again
            log_activity("password_changed", "")
            db.session.commit()
            flash("Password updated.", "success")
            return redirect(url_for("auth.account"))
    from .services import user_storage_used
    return render_template("auth/account.html", used=user_storage_used(current_user.id))
