import io
import zipfile

import pytest
from pypdf import PdfReader

from pdf_merger.web.extensions import db
from pdf_merger.web.models import Job, utcnow
from pdf_merger.web.services import purge_expired, stored_path
from datetime import timedelta

from .conftest import add_user, login, make_pdf_bytes, upload, widths_of

A = ("a.pdf", make_pdf_bytes([200, 210, 220]))
B = ("b.pdf", make_pdf_bytes([300, 310]))


def only_job():
    return db.session.scalars(db.select(Job)).one()


def download_bytes(client, job):
    r = client.get(f"/jobs/{job.id}/download")
    assert r.status_code == 200
    return r.data, r


def test_merge_in_order_with_ranges_and_bookmarks(user_client):
    r = upload(user_client, "merge", [B, A], {"ranges": ["", "2-3"], "bookmarks": "on"})
    assert r.status_code == 302
    job = only_job()
    assert job.status == "done" and job.pages == 4 and job.output_name == "merged.pdf"
    data, resp = download_bytes(user_client, job)
    assert widths_of(data) == [300, 310, 210, 220]
    assert [o.title for o in PdfReader(io.BytesIO(data)).outline] == ["b", "a"]
    assert "attachment" in resp.headers["Content-Disposition"] and resp.mimetype == "application/pdf"


def test_split_returns_zip(user_client):
    upload(user_client, "split", [A], {"every": "2"})
    data, resp = download_bytes(user_client, only_job())
    z = zipfile.ZipFile(io.BytesIO(data))
    assert z.namelist() == ["a_part01.pdf", "a_part02.pdf"]
    assert widths_of(z.read("a_part01.pdf")) == [200, 210] and resp.mimetype == "application/zip"
    assert only_job().pages == 3


def test_extract_reorders_pages(user_client):
    upload(user_client, "extract", [A], {"pages": "3,1"})
    assert widths_of(download_bytes(user_client, only_job())[0]) == [220, 200]


def test_rotate(user_client):
    upload(user_client, "rotate", [A], {"degrees": "90", "pages": "1"})
    data, _ = download_bytes(user_client, only_job())
    assert [p.get("/Rotate", 0) for p in PdfReader(io.BytesIO(data)).pages] == [90, 0, 0]


def test_encrypted_input_needs_password_and_password_is_not_stored(user_client):
    enc = ("enc.pdf", make_pdf_bytes([250], password="s3cret-pw"))
    upload(user_client, "extract", [enc], {"pages": "1"})
    j = only_job()
    assert j.status == "failed" and "password" in j.error
    db.session.delete(j); db.session.commit()
    upload(user_client, "extract", [enc], {"pages": "1", "password": "s3cret-pw"})
    j = only_job()
    assert j.status == "done" and "s3cret-pw" not in str(j.params) and "s3cret-pw" not in str(j.error)
    wrong = upload(user_client, "extract", [enc], {"pages": "1", "password": "nope"})
    assert wrong.status_code == 302


@pytest.mark.parametrize("op,files,data,message", [
    ("merge", [A], {}, "at least two"),
    ("merge", [], {}, "choose"),
    ("split", [A, B], {"every": "1"}, "exactly one"),
    ("split", [A], {"every": "0"}, "between"),
    ("split", [A], {"every": "abc"}, "whole number"),
    ("extract", [A], {"pages": ""}, "enter the pages"),
    ("extract", [A], {"pages": "x" * 300}, "too long"),
    ("rotate", [A], {"degrees": "45"}, "between"),
    ("rotate", [A], {"degrees": "100"}, "90, 180 or 270"),
    ("merge", [A, ("fake.pdf", b"this is not a pdf")], {}, "not a PDF"),
    ("merge", [A, B], {"ranges": ["1"]}, "do not match"),
])
def test_form_validation(user_client, op, files, data, message):
    r = upload(user_client, op, files, data)
    assert r.status_code == 400 and message in r.get_data(as_text=True)
    assert db.session.scalars(db.select(Job)).all() == []


def test_unknown_operation_404(user_client):
    assert user_client.get("/new/delete-everything").status_code == 404


def test_bad_page_range_recorded_as_failed_job(user_client):
    upload(user_client, "extract", [A], {"pages": "99"})
    j = only_job()
    assert j.status == "failed" and "does not exist" in j.error and not j.stored_name
    assert user_client.get(f"/jobs/{j.id}/download").status_code == 302  # nothing to download


def test_corrupt_pdf_with_valid_header_fails_cleanly(user_client):
    upload(user_client, "extract", [("bad.pdf", b"%PDF-1.4\ngarbage not a real file")], {"pages": "1"})
    j = only_job()
    assert j.status == "failed" and j.error


def test_too_many_files(user_client, app):
    app.config["MAX_FILES_PER_JOB"] = 2
    r = upload(user_client, "merge", [A, B, A])
    assert r.status_code == 400 and "at most 2" in r.get_data(as_text=True)


def test_page_limit(user_client, app):
    app.config["MAX_PAGES_PER_JOB"] = 4
    upload(user_client, "merge", [A, B])
    assert "limit is 4" in only_job().error and "1-3,7" not in only_job().error


def test_upload_size_limit(user_client, app):
    app.config["MAX_CONTENT_LENGTH"] = 2000
    big = ("big.pdf", b"%PDF-1.4\n" + b"0" * 5000)
    assert upload(user_client, "extract", [big], {"pages": "1"}).status_code == 413


def test_quota_enforced(user_client, app, alice):
    app.config["USER_QUOTA_MB"] = 0
    r = upload(user_client, "extract", [A], {"pages": "1"})
    assert r.status_code == 400 and "quota" in r.get_data(as_text=True)


def test_quota_blocks_result_that_would_exceed(user_client, app):
    app.config["USER_QUOTA_MB"] = 1
    upload(user_client, "extract", [A], {"pages": "1"})
    j = only_job()
    assert j.status == "done"
    j.output_size = 1024 * 1024 - 10
    db.session.commit()
    upload(user_client, "extract", [A], {"pages": "1"})
    assert "quota" in db.session.scalars(db.select(Job).order_by(Job.id.desc())).first().error


def test_xss_in_filename_is_escaped(user_client):
    r = upload(user_client, "extract", [("<script>alert(1)</script>.pdf", A[1])], {"pages": "1"}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "<script>alert(1)" not in html
    jobs = user_client.get("/jobs").get_data(as_text=True)
    assert "<script>alert" not in jobs


def test_path_traversal_filename_is_sanitised(user_client, app):
    upload(user_client, "extract", [("../../etc/passwd.pdf", A[1])], {"pages": "1"})
    j = only_job()
    assert "/" not in j.input_names[0] and ".." not in j.input_names[0]
    assert stored_path(j) is not None


def test_tampered_stored_name_is_refused(user_client):
    upload(user_client, "extract", [A], {"pages": "1"})
    j = only_job()
    j.stored_name = "../../../etc/passwd"
    db.session.commit()
    assert stored_path(j) is None
    assert user_client.get(f"/jobs/{j.id}/download").status_code == 302


# ------------------------------------------------------------ authorization
def test_users_cannot_see_or_touch_each_others_jobs(app, user_client):
    upload(user_client, "extract", [A], {"pages": "1"})
    jid = only_job().id
    add_user("eve@example.com", "Eve")
    eve = app.test_client()
    login(eve, "eve@example.com")
    assert eve.get(f"/jobs/{jid}").status_code == 404
    assert eve.get(f"/jobs/{jid}/download").status_code == 404
    assert eve.post(f"/jobs/{jid}/delete").status_code == 404
    assert "a.pdf" not in eve.get("/jobs").get_data(as_text=True)
    assert db.session.get(Job, jid) is not None


def test_delete_job_removes_file(user_client):
    upload(user_client, "extract", [A], {"pages": "1"})
    j = only_job()
    path = stored_path(j)
    assert path.exists()
    assert user_client.post(f"/jobs/{j.id}/delete").status_code == 302
    assert not path.exists() and db.session.scalars(db.select(Job)).all() == []


def test_expired_results_are_purged_but_history_kept(user_client):
    upload(user_client, "extract", [A], {"pages": "1"})
    j = only_job()
    path = stored_path(j)
    j.expires_at = utcnow() - timedelta(days=1)
    db.session.commit()
    assert purge_expired() == 1
    assert not path.exists()
    j = only_job()
    assert j.stored_name is None and not j.available
    page = user_client.get(f"/jobs/{j.id}").get_data(as_text=True)
    assert "expired" in page


# ------------------------------------------------------------ listing
def seed_jobs(client, n):
    for i in range(n):
        upload(client, "extract", [(f"doc{i}.pdf", A[1])], {"pages": "1"})


def test_pagination_search_filter_sort(user_client):
    seed_jobs(user_client, 7)
    upload(user_client, "extract", [A], {"pages": "99"})  # one failed job
    p1 = user_client.get("/jobs").get_data(as_text=True)
    assert "Page 1 of 3" in p1
    assert "Page 3 of 3" in user_client.get("/jobs?page=3").get_data(as_text=True)
    assert user_client.get("/jobs?page=999").status_code == 200  # out of range is not an error
    assert user_client.get("/jobs?page=abc").status_code == 200
    only = user_client.get("/jobs?q=doc3").get_data(as_text=True)
    assert "doc3.pdf" in only and "doc4.pdf" not in only
    failed = user_client.get("/jobs?status=failed").get_data(as_text=True)
    assert "failed" in failed and "doc1.pdf" not in failed
    assert "No jobs match" in user_client.get("/jobs?q=zzzz").get_data(as_text=True)
    assert user_client.get("/jobs?sort=bogus&op=bogus&status=bogus").status_code == 200


def test_search_treats_wildcards_literally(user_client):
    seed_jobs(user_client, 2)
    assert "No jobs match" in user_client.get("/jobs?q=%25").get_data(as_text=True)


def test_empty_states(user_client):
    assert "No jobs yet" in user_client.get("/").get_data(as_text=True)
    assert "No jobs yet" in user_client.get("/jobs").get_data(as_text=True)


def test_csv_export_columns_and_content(user_client):
    upload(user_client, "extract", [("my file.pdf", A[1])], {"pages": "1"})
    r = user_client.get("/jobs/export.csv")
    assert r.mimetype == "text/csv" and "attachment" in r.headers["Content-Disposition"]
    lines = r.get_data(as_text=True).splitlines()
    assert lines[0] == "id,created_utc,operation,status,inputs,output,pages,size_bytes,error"
    assert len(lines) == 2 and "my file.pdf" in lines[1] and ",done," in lines[1]


def test_csv_safe_blocks_formula_injection():
    from pdf_merger.web.security import csv_safe
    for evil in ["=1+1", "+cmd", "-2", "@SUM(A1)", "\tx"]:
        assert csv_safe(evil).startswith("'")
    assert csv_safe("normal") == "normal" and csv_safe(None) == ""
