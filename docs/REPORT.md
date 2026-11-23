# Project report

A later production-readiness audit is in [AUDIT.md](AUDIT.md).

## 1. Starting point
A Python CLI/library (~200 lines) built on pypdf with 26 tests. Its git history already held a round of fixes (atomic writes, `.PDF` folders, directory outputs, split pre-checks, owner-locked PDFs); this work builds on that commit. No web interface, accounts or database existed.

## 2. Bugs / weaknesses fixed in this engagement
| # | Issue | Fix |
|---|-------|-----|
| 1 | Encrypted input silently produced an unencrypted output | Warning logged/printed; web UI states results are never protected |
| 2 | `--password` exposed in shell history / process list | `--ask-password` (hidden prompt) and `PDF_MERGER_PASSWORD` env var |
| 3 | Page ranges accepted Unicode digits (`１`, `٣`) and rejected `1 - 3` | ASCII-only digits; spaces around `-` allowed |
| 4 | `max_pages` limit existed only in the API | `--max-pages` CLI option |
| 5 | Misleading rotate error text for negative angles | Message clarified |
| 6 | No packaging / console command / `__main__` guard | `pyproject.toml`, `pdf-merger` command, guard added |
| 7 | README stale (test count, version) | Rewritten |
| 8 | Test-harness only: Flask-Login user cache leaked between test clients, hiding authorization behaviour | Fixture clears the cache per request, matching production |

## 3. Features added (web app, `pdf_merger/web`)
Accounts (register/login/logout/change password) · roles `admin`/`user` · merge, split (ZIP), extract, rotate with ordered multi-file upload and per-file page ranges · job history with search, filter, sort, pagination, CSV export, delete · result expiry + `purge-expired` · per-user quota · admin overview with usage chart · user management (create, disable/enable, promote/demote, unlock) · activity log with filters and CSV export · `/healthz` · admin CLI (`create-admin`, `set-password`, `purge-expired`) · responsive, dark-mode aware UI with empty/error/loading states.
Deliberately **not** added: real-time features, e-mail notifications, third-party API integrations, AI features – none fit the product, and the brief said not to add unnecessary features.

## 4. Architecture
```
Browser ──HTTPS──> reverse proxy ──> gunicorn ──> Flask app (pdf_merger.web)
                                       ├─ auth / main / admin blueprints
                                       ├─ services.py  (validate upload → temp dir → pdf_merger.core → storage)
                                       ├─ SQLAlchemy ─> SQLite (default) or PostgreSQL
                                       └─ storage/<user_id>/<random>.pdf|zip
```
`pdf_merger.core` is untouched and remains usable as a CLI/library.

## 5. Database & migrations
Tables: `users`, `jobs`, `activity_logs` (migration `810757cb6b1b_initial_schema`). Constraints: unique e-mail, role/operation/status CHECKs, foreign keys with `ON DELETE CASCADE` (jobs) / `SET NULL` (log). Indexes: `jobs(user_id, created_at)`, `jobs(status)`, `jobs(expires_at)`, `activity_logs(created_at|user_id|action)`. SQLite foreign keys are switched on explicitly. Apply with `flask db upgrade -d migrations`. Verified: upgrade, downgrade, re-upgrade, and no drift between models and migration (automated test).

## 6. Testing – actual results
| Suite | Result |
|---|---|
| Library + CLI (`tests/test_core.py`) | 34 passed |
| Web app (`tests/web`) | 80 passed |
| **Total** | **131 passed (see docs/AUDIT.md for the later audit, which also ran PostgreSQL)** |
Covered: registration/validation, login, lockout, rate limit, open-redirect, disabled users, change password, authorization (cross-user isolation, 403 for admin pages), CSRF, security headers, no inline scripts/styles, all four operations, encrypted PDFs, invalid/corrupt/oversized uploads, quotas, expiry, path-traversal and tampered DB values, XSS in file names, pagination/search/filter/sort, CSV injection, admin actions and last-admin protection, CLI commands, production configuration checks, migrations.
Browser run (Chromium via Playwright, gunicorn with 2 workers on a migrated DB): register → login → reorder files → merge with page range → download and inspect PDF (4 pages) → invalid upload message → failed-job path → filter → delete with confirm → admin pages; desktop 1280px, phone 375px (no horizontal scroll, menu works) and dark mode screenshots reviewed; no CSP violations or script errors (only the expected 400/403 responses).
**Not tested:** the Docker image build (no Docker daemon in my sandbox; the entrypoint script and gunicorn start were run directly), PostgreSQL, Redis rate-limit storage, load/performance testing, Safari/Firefox, screen-reader testing.

## 7. Security improvements
Scrypt-hashed passwords with policy (length, mixed characters, common-password check) · timing-equalised login and generic failure message · lockout after 5 failures (15 min) + per-IP rate limit · session reset on login, HttpOnly/SameSite cookies, `Secure` in production, expiring sessions, disabled users logged out immediately · CSRF tokens on every state-changing form · POST-only logout · strict CSP (no inline JS/CSS), nosniff, frame denial, HSTS, `no-store` · Jinja auto-escaping · ORM queries only (no string SQL), LIKE wildcards escaped · uploads: size cap, PDF signature check, count and page limits, random storage names, sanitised display names, resolved-path containment check · ownership checks return 404 · CSV formula-injection guard · secrets only from environment, production refuses to boot without a strong `SECRET_KEY` · passwords for PDFs are never stored or logged · audit trail of logins, admin actions, jobs, downloads.

## 8. Performance
Indexes for every list/filter query, pagination everywhere, uploads processed in a private temp dir and removed afterwards, results stream via `send_file`. Not benchmarked.

## 9. Known limitations
- PDFs are processed in-request and in memory (pypdf); the 50 MB / 2000-page caps and 120 s gunicorn timeout bound this, but a malicious or huge PDF can still tie up a worker. A job queue would be the next step.
- Rate limiting uses per-process memory unless `RATELIMIT_STORAGE_URI` points to Redis.
- No password-reset e-mail (admins use `flask set-password`); no 2FA.
- Registration is open by default – set `ALLOW_REGISTRATION=false` for private deployments.
- Local-disk storage; multi-server deployments need shared storage.
- Merge does not combine form fields; outputs are never encrypted.
