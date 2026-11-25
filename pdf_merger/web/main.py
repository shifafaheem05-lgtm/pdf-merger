from __future__ import annotations

import csv
import io

from flask import (Blueprint, Response, abort, current_app, flash, redirect, render_template, request,
                   send_file, url_for)
from flask_login import current_user, login_required
from sqlalchemy import func

from .audit import log_activity
from .extensions import db, limiter
from .models import Job, utcnow
from .security import clean_text, csv_safe
from .services import OPERATIONS, FormError, process, remove_result, stored_path, user_storage_used

bp = Blueprint("main", __name__)


def _own_job_or_404(job_id: int) -> Job:
    job = db.session.get(Job, job_id)
    if job is None or job.user_id != current_user.id:  # same answer for "missing" and "not yours"
        abort(404)
    return job


def _jobs_query(args):
    """Search / filter / sort the current user's jobs from query-string arguments."""
    q = clean_text(args.get("q"), 100)
    op = clean_text(args.get("op"), 20)
    status = clean_text(args.get("status"), 20)
    sort = clean_text(args.get("sort"), 10) or "new"
    stmt = db.select(Job).where(Job.user_id == current_user.id)
    if q:
        stmt = stmt.where(db.or_(Job.output_name.icontains(q, autoescape=True),
                                 db.cast(Job.input_names, db.String).icontains(q, autoescape=True)))
    if op in OPERATIONS:
        stmt = stmt.where(Job.operation == op)
    if status in ("done", "failed"):
        stmt = stmt.where(Job.status == status)
    order = {"old": Job.created_at.asc(), "size": Job.output_size.desc(), "new": Job.created_at.desc()}
    stmt = stmt.order_by(order.get(sort, order["new"]), Job.id.desc())
    return stmt, {"q": q, "op": op, "status": status, "sort": sort if sort in order else "new"}


@bp.route("/")
@login_required
def index():
    uid = current_user.id
    totals = db.session.execute(
        db.select(func.count(Job.id),
                  func.coalesce(func.sum(db.case((Job.status == "done", 1), else_=0)), 0),
                  func.coalesce(func.sum(Job.pages), 0)).where(Job.user_id == uid)).one()
    recent = db.session.scalars(db.select(Job).where(Job.user_id == uid).order_by(Job.created_at.desc(), Job.id.desc()).limit(5)).all()
    quota = current_app.config["USER_QUOTA_MB"] * 1024 * 1024
    return render_template("index.html", total=totals[0], done=int(totals[1]), pages=int(totals[2]),
                           recent=recent, used=user_storage_used(uid), quota=quota, operations=OPERATIONS)


@bp.route("/new/<op>", methods=["GET", "POST"])
@login_required
@limiter.limit(lambda: f"{current_app.config['JOBS_PER_HOUR']} per hour", methods=["POST"])
def new_job(op):
    if op not in OPERATIONS:
        abort(404)
    if request.method == "POST":
        try:
            job = process(current_user, op, request.files.getlist("files"), request.form)
        except FormError as exc:
            flash(str(exc), "error")
            if any(f.filename for f in request.files.getlist("files")):
                flash("Browsers cannot keep a chosen file after an error, so please choose your file again.", "info")
            return render_template("new_job.html", op=op, meta=OPERATIONS[op], form=request.form), 400
        if job.status == "done":
            flash("Done! Your file is ready to download.", "success")
        # a failed job is explained on its own page, so it is not flashed a second time
        return redirect(url_for("main.job_detail", job_id=job.id))
    return render_template("new_job.html", op=op, meta=OPERATIONS[op], form={})


@bp.route("/jobs")
@login_required
def jobs():
    stmt, filters = _jobs_query(request.args)
    page = min(max(request.args.get("page", 1, type=int), 1), 100000)
    pagination = db.paginate(stmt, page=page, per_page=current_app.config["PAGE_SIZE"], error_out=False)
    return render_template("jobs.html", pagination=pagination, filters=filters, operations=OPERATIONS)


@bp.route("/jobs/export.csv")
@login_required
def export_jobs():
    stmt, _ = _jobs_query(request.args)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "created_utc", "operation", "status", "inputs", "output", "pages", "size_bytes", "error"])
    for j in db.session.scalars(stmt.limit(10000)):
        writer.writerow([j.id, j.created_at.isoformat(timespec="seconds"), j.operation, j.status,
                         csv_safe("; ".join(j.input_names)), csv_safe(j.output_name), j.pages or "",
                         j.output_size, csv_safe(j.error)])
    log_activity("export_jobs", "")
    db.session.commit()
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=pdf-jobs.csv"})


@bp.route("/jobs/<int(max=2147483647):job_id>")
@login_required
def job_detail(job_id):
    job = _own_job_or_404(job_id)
    can_download = job.available and stored_path(job) is not None  # the file may have vanished from disk
    gone = job.status == "done" and not can_download
    return render_template("job_detail.html", job=job, can_download=can_download, gone=gone)


@bp.route("/jobs/<int(max=2147483647):job_id>/download")
@login_required
def download(job_id):
    job = _own_job_or_404(job_id)
    path = stored_path(job) if job.available else None  # `available` also checks the expiry date
    if path is None:
        flash("This result is no longer available (it expired or was deleted).", "error")
        return redirect(url_for("main.job_detail", job_id=job.id))
    log_activity("download", f"#{job.id} {job.output_name}")
    db.session.commit()
    return send_file(path, as_attachment=True, download_name=job.output_name or "result.pdf",
                     mimetype="application/zip" if path.suffix == ".zip" else "application/pdf")


@bp.route("/jobs/<int(max=2147483647):job_id>/delete", methods=["POST"])
@login_required
def delete_job(job_id):
    job = _own_job_or_404(job_id)
    remove_result(job)
    log_activity("job_deleted", f"#{job.id}")
    db.session.delete(job)
    db.session.commit()
    flash("Job deleted.", "success")
    return redirect(url_for("main.jobs"))


@bp.route("/favicon.ico")
def favicon():
    return redirect(url_for("static", filename="favicon.svg"), code=301)


@bp.route("/healthz")
def healthz():
    try:
        db.session.execute(db.text("SELECT 1"))
    except Exception:
        return {"status": "error"}, 503
    return {"status": "ok", "time": utcnow().isoformat(timespec="seconds")}
