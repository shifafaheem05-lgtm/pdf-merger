"""Job processing: validate uploads, run the PDF library in a private temp dir, store the result."""
from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import unicodedata
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path

from flask import current_app
from pypdf import PdfReader
from sqlalchemy import func

from .. import core
from ..core import MergeInput, PdfToolError
from .audit import log_activity
from .extensions import db
from .models import Job, utcnow
from .security import clean_text, has_control_chars

log = logging.getLogger(__name__)

OPERATIONS = {
    "merge": {"label": "Merge", "multi": True,
              "help": "Combine two or more PDFs into one, in the order shown. Optionally pick pages per file."},
    "split": {"label": "Split", "multi": False,
              "help": "Cut one PDF into parts of N pages each. You get a ZIP with all parts."},
    "extract": {"label": "Extract pages", "multi": False,
                "help": "Keep only the pages you choose, in the order you choose (e.g. 3,1,5-7)."},
    "rotate": {"label": "Rotate", "multi": False,
               "help": "Turn all or selected pages clockwise by 90, 180 or 270 degrees."},
}
STORED_RE = re.compile(r"^[0-9a-f]{32}\.(pdf|zip)$")


def display_name(raw: str | None) -> str:
    """A safe, readable version of an uploaded file name. Keeps any language and emoji; removes
    folders, control and invisible characters (including right-to-left overrides that fake extensions)
    and characters that are special in file systems or headers."""
    name = unicodedata.normalize("NFKC", raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = re.sub(r'[<>:"|?*;]', "_", name).strip(" .")
    if len(name) > 120:  # keep the extension when shortening
        stem, dot, ext = name.rpartition(".")
        name = (stem[:110] + dot + ext[:8]) if dot and len(ext) <= 8 else name[:120]
    return name or "document.pdf"


_PAGE_HINT = " A page list looks like 1-3,7 (the first page is number 1)."


def friendly_error(message: str, temp_names: dict[str, str]) -> str:
    """Turn a library message into something a first-time user can act on."""
    for temp, original in temp_names.items():
        message = message.replace(temp, f"\u2018{original}\u2019")
    low = message.lower()
    if m := re.match(r"^(.*) is password protected", message):
        text = (f"{m.group(1)} is password protected. Open \u201cPassword-protected file?\u201d under the file box, "
                "type its password and try again.")
    elif m := re.match(r"^wrong password for (.*)$", message):
        text = f"That password does not open {m.group(1)}. Check it and try again."
    elif m := re.match(r"^cannot read (.*?): ", message):
        text = f"{m.group(1)} looks damaged or is not a valid PDF, so it could not be read."
    elif "needs the 'cryptography' package" in low:
        text = "This file uses a kind of protection that this server cannot open."
    elif m := re.match(r"^too many pages: (\d+) \(limit is (\d+)\)", low):
        text = f"The result would have {m.group(1)} pages, but the limit is {m.group(2)}. Use fewer or smaller files."
    elif any(w in low for w in ("page numbers start", "page range", "goes backwards", "does not exist")):
        text = message[0].upper() + message[1:].rstrip(".") + "." + _PAGE_HINT
    else:
        text = message[0].upper() + message[1:].rstrip(".") + "."
    return text[:500]


class FormError(Exception):
    """A mistake in the submitted form; shown to the user, no job is recorded."""


# ---------------------------------------------------------------- storage helpers
def storage_root() -> Path:
    return Path(current_app.config["STORAGE_DIR"])


def user_dir(user_id: int) -> Path:
    return storage_root() / str(int(user_id))


def stored_path(job: Job) -> Path | None:
    """Absolute path of a job's result, or None. Defends against tampered DB values."""
    if not job.stored_name or not STORED_RE.match(job.stored_name):
        return None
    root = storage_root().resolve()
    path = (user_dir(job.user_id) / job.stored_name).resolve()
    if root not in path.parents or not path.is_file():
        return None
    return path


def user_storage_used(user_id: int) -> int:
    return db.session.scalar(
        db.select(func.coalesce(func.sum(Job.output_size), 0)).where(Job.user_id == user_id, Job.stored_name.is_not(None))
    ) or 0


def remove_result(job: Job) -> None:
    path = stored_path(job)
    if path:
        try:
            path.unlink()
        except OSError:
            log.warning("could not delete %s", path, exc_info=True)
    job.stored_name = None
    job.output_size = 0


def purge_expired(user_id: int | None = None) -> int:
    """Delete result files of expired jobs (history rows stay). Returns the number purged.

    Called by `flask purge-expired` (all users) and before every new job (that user only), so
    retention and quotas hold even if the scheduled clean-up is not set up.
    """
    stmt = db.select(Job).where(Job.stored_name.is_not(None), Job.expires_at < utcnow())
    if user_id is not None:
        stmt = stmt.where(Job.user_id == user_id)
    jobs = db.session.scalars(stmt).all()
    for job in jobs:
        remove_result(job)
    if user_id is None:
        from . import sessions
        sessions.purge_stale()
        from .models import ActivityLog
        cutoff = utcnow() - timedelta(days=current_app.config["ACTIVITY_RETENTION_DAYS"])
        old = db.session.execute(db.delete(ActivityLog).where(ActivityLog.created_at < cutoff)).rowcount
        log_activity("purge", f"{len(jobs)} expired result(s) and {old} old log entries removed", actor="system")
    if jobs or user_id is None:
        db.session.commit()
    return len(jobs)


# ---------------------------------------------------------------- form parsing
def _looks_like_pdf(storage) -> bool:
    head = storage.stream.read(1024)
    storage.stream.seek(0)
    return b"%PDF-" in head


def _int_field(form, name: str, low: int, high: int, label: str) -> int:
    try:
        value = int(form.get(name, "").strip())
    except ValueError:
        raise FormError(f"{label} must be a whole number.") from None
    if not low <= value <= high:
        raise FormError(f"{label} must be between {low} and {high}.")
    return value


def _pages_field(form, name: str, required: bool) -> str:
    raw = form.get(name) or ""
    if has_control_chars(raw):
        raise FormError("The page list contains characters that are not allowed.")
    value = raw.strip()
    if required and not value:
        raise FormError("Please enter the pages to use, e.g. 1-3,7.")
    if len(value) > 200:
        raise FormError("The page list is too long.")
    return value or "all"


# ---------------------------------------------------------------- main entry point
def process(user, op: str, uploads, form) -> Job:
    """Run one operation for `user`. Returns the saved Job (status done or failed)."""
    cfg = current_app.config
    if op not in OPERATIONS:
        raise FormError("Unknown operation.")
    files = [f for f in uploads if f and f.filename]
    if not files:
        raise FormError("Please choose a PDF file.")
    if OPERATIONS[op]["multi"]:
        if len(files) < 2:
            raise FormError("Choose at least two PDF files to merge.")
        if len(files) > cfg["MAX_FILES_PER_JOB"]:
            raise FormError(f"You can merge at most {cfg['MAX_FILES_PER_JOB']} files at once.")
    elif len(files) != 1:
        raise FormError("Please choose exactly one PDF file.")
    for f in files:
        if not _looks_like_pdf(f):
            raise FormError(f"'{display_name(f.filename)}' is not a PDF file.")

    password = (form.get("password") or "")[:256] or None
    if password and has_control_chars(password):
        raise FormError("The PDF password contains characters that are not allowed.")
    params: dict = {}
    ranges: list = []
    if op == "merge":
        ranges = [clean_text(r, 200) for r in form.getlist("ranges")]
        if ranges and len(ranges) != len(files):
            raise FormError("Page ranges do not match the chosen files.")
        params = {"bookmarks": form.get("bookmarks") == "on", "ranges": [r or "all" for r in ranges] or None}
    elif op == "split":
        params = {"every": _int_field(form, "every", 1, 1000, "Pages per part")}
    elif op == "extract":
        params = {"pages": _pages_field(form, "pages", required=True)}
    elif op == "rotate":
        params = {"degrees": _int_field(form, "degrees", 90, 270, "Degrees"), "pages": _pages_field(form, "pages", False)}
        if params["degrees"] not in (90, 180, 270):
            raise FormError("Degrees must be 90, 180 or 270.")

    purge_expired(user.id)
    quota = cfg["USER_QUOTA_MB"] * 1024 * 1024
    if user_storage_used(user.id) >= quota:
        raise FormError("Your storage quota is full. Delete some old results first.")

    names = [display_name(f.filename) for f in files]
    stem = (Path(names[0]).stem or "document")[:100]
    job = Job(user_id=user.id, operation=op, status="done", input_names=names,
              params={k: v for k, v in params.items() if v is not None},
              expires_at=Job.expiry(cfg["RETENTION_DAYS"]))
    max_pages = cfg["MAX_PAGES_PER_JOB"]

    with tempfile.TemporaryDirectory(prefix="pdfjob-") as tmp:
        tmp_dir = Path(tmp)
        paths = []
        for i, f in enumerate(files, 1):
            p = tmp_dir / f"in_{i:03d}.pdf"
            f.save(p)
            paths.append(p)
        out = tmp_dir / "out.pdf"
        try:
            if op == "merge":
                inputs = [MergeInput(p, ranges[i] if ranges and ranges[i] else None, None, Path(names[i]).stem)
                          for i, p in enumerate(paths)]
                core.merge(inputs, out, bookmarks=params["bookmarks"], password=password, max_pages=max_pages)
                result, job.output_name = out, "merged.pdf"
            elif op == "extract":
                core.extract(paths[0], out, params["pages"], password=password, max_pages=max_pages)
                result, job.output_name = out, f"{stem}_extract.pdf"
            elif op == "rotate":
                core.rotate(paths[0], out, params["degrees"], params["pages"], password=password, max_pages=max_pages)
                result, job.output_name = out, f"{stem}_rotated.pdf"
            else:  # split
                parts = core.split(paths[0], tmp_dir / "parts", params["every"], password=password, max_pages=max_pages)
                result, job.output_name = tmp_dir / "out.zip", f"{stem}_parts.zip"
                with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as zf:
                    for n, part in enumerate(parts, 1):
                        zf.write(part, f"{stem}_part{n:0{max(2, len(str(len(parts))))}d}.pdf")
            size = result.stat().st_size
            if user_storage_used(user.id) + size > quota:
                raise PdfToolError("This result would exceed your storage quota. Delete some old results first.")
            if result.suffix == ".pdf":
                job.pages = len(PdfReader(str(result)).pages)
            else:
                job.pages = core.info(paths[0], password)["pages"]
            stored = f"{uuid.uuid4().hex}{result.suffix}"
            dest = user_dir(user.id)
            dest.mkdir(parents=True, exist_ok=True)
            part = dest / (stored + ".part")
            shutil.copyfile(result, part)          # copy under a temporary name ...
            os.replace(part, dest / stored)        # ... then rename: never a half-written result
            job.stored_name, job.output_size = stored, size
        except PdfToolError as exc:
            log.info("job failed (%s): %s", op, exc)
            temp = {f"in_{i:03d}.pdf": n for i, n in enumerate(names, 1)}
            job.status, job.error, job.output_name = "failed", friendly_error(str(exc), temp), None
        except Exception:  # never show internals to the user, but never hide them from the logs
            log.exception("unexpected error while running %s", op)
            job.status, job.output_name = "failed", None
            job.error = "The file could not be processed (it may be damaged or use unsupported features)."

    try:
        db.session.add(job)
        db.session.flush()
        log_activity("job_" + job.status, f"{op} #{job.id}: {', '.join(names)[:200]}", user=user)
        db.session.commit()
    except Exception:
        db.session.rollback()
        if job.stored_name:  # do not leave an orphaned file behind if the database write failed
            (user_dir(user.id) / job.stored_name).unlink(missing_ok=True)
        raise
    return job
