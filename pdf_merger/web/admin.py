from __future__ import annotations

import csv
import io
from datetime import timedelta
from functools import wraps

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func

from . import sessions
from .audit import log_activity
from .extensions import db
from .models import ROLES, ActivityLog, Job, User, utcnow
from .security import clean_text, csv_safe, has_control_chars, normalize_email, password_problem, valid_email

bp = Blueprint("admin", __name__, url_prefix="/admin")


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def _active_admin_count() -> int:
    return db.session.scalar(db.select(func.count(User.id)).where(User.role == "admin", User.active.is_(True)))


@bp.route("/")
@admin_required
def dashboard():
    now = utcnow()
    week_ago = now - timedelta(days=6)
    users_total = db.session.scalar(db.select(func.count(User.id)))
    users_active = db.session.scalar(db.select(func.count(User.id)).where(User.active.is_(True)))
    jobs_total = db.session.scalar(db.select(func.count(Job.id)))
    failed = db.session.scalar(db.select(func.count(Job.id)).where(Job.status == "failed"))
    storage = db.session.scalar(db.select(func.coalesce(func.sum(Job.output_size), 0)).where(Job.stored_name.is_not(None)))
    pages = db.session.scalar(db.select(func.coalesce(func.sum(Job.pages), 0)).where(Job.status == "done"))
    by_op = dict(db.session.execute(db.select(Job.operation, func.count(Job.id)).group_by(Job.operation)).all())
    per_day = {str(k)[:10]: v for k, v in db.session.execute(
        db.select(func.date(Job.created_at), func.count(Job.id)).where(Job.created_at >= week_ago.replace(hour=0, minute=0, second=0, microsecond=0))
        .group_by(func.date(Job.created_at))).all()}
    days = [((now - timedelta(days=i)).date()) for i in range(6, -1, -1)]
    daily = [(d.strftime("%a %d"), int(per_day.get(d.isoformat(), 0))) for d in days]
    recent = db.session.scalars(db.select(ActivityLog).order_by(ActivityLog.id.desc()).limit(8)).all()
    return render_template("admin/dashboard.html", users_total=users_total, users_active=users_active,
                           jobs_total=jobs_total, failed=failed, storage=storage, pages=pages,
                           by_op=by_op, daily=daily, max_daily=max([c for _, c in daily] + [1]), recent=recent)


@bp.route("/users")
@admin_required
def users():
    q = clean_text(request.args.get("q"), 100)
    stmt = db.select(User).order_by(User.created_at.desc(), User.id.desc())
    if q:
        stmt = stmt.where(db.or_(User.email.icontains(q, autoescape=True), User.name.icontains(q, autoescape=True)))
    page = min(max(request.args.get("page", 1, type=int), 1), 100000)
    pagination = db.paginate(stmt, page=page, per_page=current_app.config["PAGE_SIZE"], error_out=False)
    counts = dict(db.session.execute(db.select(Job.user_id, func.count(Job.id)).group_by(Job.user_id)).all())
    return render_template("admin/users.html", pagination=pagination, q=q, counts=counts)


@bp.route("/users/new", methods=["GET", "POST"])
@admin_required
def new_user():
    form = {"email": "", "name": "", "role": "user"}
    if request.method == "POST":
        email = normalize_email(request.form.get("email"))
        name = " ".join((request.form.get("name") or "").split())
        role = request.form.get("role", "user")
        password = request.form.get("password") or ""
        form = {"email": email, "name": name, "role": role}
        error = None
        if not name or len(name) > 80 or has_control_chars(name):
            error = "Please enter a name (up to 80 characters, no control characters)."
        elif not valid_email(email):
            error = "Please enter a valid email address."
        elif role not in ROLES:
            error = "Invalid role."
        else:
            error = password_problem(password, email, name)
        if not error and db.session.scalar(db.select(User.id).where(User.email == email)):
            error = "An account with this email already exists."
        if error:
            flash(error, "error")
            return render_template("admin/new_user.html", form=form), 400
        user = User(email=email, name=name, role=role)
        user.set_password(password)
        db.session.add(user)
        log_activity("admin_user_created", f"{email} ({role})")
        db.session.commit()
        flash(f"User {email} created.", "success")
        return redirect(url_for("admin.users"))
    return render_template("admin/new_user.html", form=form)


def _target_user(user_id: int) -> User:
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    return user


@bp.route("/users/<int(max=2147483647):user_id>/active", methods=["POST"])
@admin_required
def set_active(user_id):
    user = _target_user(user_id)
    make_active = request.form.get("active") == "1"
    if not make_active:
        if user.id == current_user.id:
            flash("You cannot disable your own account.", "error")
            return redirect(url_for("admin.users"))
        if user.is_admin and user.active and _active_admin_count() <= 1:
            flash("At least one active administrator is required.", "error")
            return redirect(url_for("admin.users"))
    user.active = make_active
    if not make_active:
        sessions.end_all(user.id)
    log_activity("admin_user_enabled" if make_active else "admin_user_disabled", user.email)
    db.session.commit()
    flash(f"{user.email} {'enabled' if make_active else 'disabled'}.", "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int(max=2147483647):user_id>/role", methods=["POST"])
@admin_required
def set_role(user_id):
    user = _target_user(user_id)
    role = request.form.get("role")
    if role not in ROLES:
        abort(400)
    if user.role == "admin" and role != "admin":
        if user.id == current_user.id:
            flash("You cannot remove your own administrator role.", "error")
            return redirect(url_for("admin.users"))
        if user.active and _active_admin_count() <= 1:
            flash("At least one active administrator is required.", "error")
            return redirect(url_for("admin.users"))
    user.role = role
    log_activity("admin_role_changed", f"{user.email} -> {role}")
    db.session.commit()
    flash(f"{user.email} is now {role}.", "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int(max=2147483647):user_id>/unlock", methods=["POST"])
@admin_required
def unlock(user_id):
    user = _target_user(user_id)
    user.failed_logins, user.locked_until = 0, None
    log_activity("admin_user_unlocked", user.email)
    db.session.commit()
    flash(f"{user.email} unlocked.", "success")
    return redirect(url_for("admin.users"))


def _activity_query(args):
    q = clean_text(args.get("q"), 100)
    action = clean_text(args.get("action"), 40)
    stmt = db.select(ActivityLog).order_by(ActivityLog.id.desc())
    if q:
        stmt = stmt.where(db.or_(ActivityLog.actor.icontains(q, autoescape=True), ActivityLog.detail.icontains(q, autoescape=True)))
    if action:
        stmt = stmt.where(ActivityLog.action == action)
    return stmt, {"q": q, "action": action}


@bp.route("/activity")
@admin_required
def activity():
    stmt, filters = _activity_query(request.args)
    page = min(max(request.args.get("page", 1, type=int), 1), 100000)
    pagination = db.paginate(stmt, page=page, per_page=25, error_out=False)
    actions = [a for (a,) in db.session.execute(db.select(ActivityLog.action).distinct().order_by(ActivityLog.action))]
    return render_template("admin/activity.html", pagination=pagination, filters=filters, actions=actions)


@bp.route("/activity.csv")
@admin_required
def activity_csv():
    stmt, _ = _activity_query(request.args)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "time_utc", "actor", "action", "detail", "ip"])
    for a in db.session.scalars(stmt.limit(50000)):
        writer.writerow([a.id, a.created_at.isoformat(timespec="seconds"), csv_safe(a.actor), a.action, csv_safe(a.detail), a.ip or ""])
    log_activity("export_activity", "")
    db.session.commit()
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=activity.csv"})
