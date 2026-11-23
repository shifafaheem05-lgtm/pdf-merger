# Production-readiness audit

Scope: whole repository (library, CLI, web app, migrations, Docker files, templates, JS/CSS, tests).
Method: read every module; ran the suite on SQLite and **PostgreSQL 16**, in a clean virtualenv and a version-locked one; probed a live gunicorn (2 workers) with hostile and heavy requests; drove the UI in Chromium at 1280/768/375 px, light and dark, with the axe accessibility engine.

## Issues found and fixed
| # | Severity | Issue | Fix | Files |
|---|---|---|---|---|
| 1 | High | `DATABASE_URL=postgresql://…` crashed at start: SQLAlchemy 2.x expects psycopg 3, requirements shipped psycopg2 | Switched to `psycopg[binary]` (new `requirements-postgres.txt`); URLs are normalised to `postgresql+psycopg://` | config.py, requirements-*.txt, Dockerfile |
| 2 | High | Expired results stayed downloadable until a cron job ran (contradicted the "available until" date) | Download checks expiry; every new job first purges that user's expired results (also frees quota) | models.py, main.py, services.py |
| 3 | High | Fresh checkout without `SECRET_KEY` crashed (instance folder not yet created) and a per-process key would break sessions/CSRF across workers | Instance folder created first; a persistent 0600 dev key is stored on disk | web/__init__.py |
| 4 | High | Docker: unprivileged user could not create `/app/instance` | `INSTANCE_PATH=/data/instance`; unwritable instance dir tolerated when everything is configured explicitly | Dockerfile, web/__init__.py |
| 5 | Medium | NUL/control characters in names, e-mails, search boxes, filters, page lists → HTTP 500 on PostgreSQL | Central `clean_text` / `has_control_chars`, applied to every user-supplied string | security.py, auth.py, admin.py, main.py, services.py |
| 6 | Medium | Admin 7-day chart showed zeros on PostgreSQL (date objects vs strings) | Keys normalised | admin.py |
| 7 | Medium | SQLite foreign-key hook was registered globally and would break other databases in the same process; no WAL/busy timeout with several workers | Hook only acts on real SQLite connections; foreign keys, WAL, 5 s busy timeout | web/__init__.py |
| 8 | Medium | Orphaned files if the DB write failed; non-atomic result copy | Copy to `.part` then rename; remove file and roll back on failure | services.py |
| 9 | Medium | Expired page + "Sign out"/login showed a raw error page; reason for CSRF failures was invisible (proxy mis-configuration looked like a login loop) | Unauthenticated CSRF failures redirect to sign-in with a friendly message; every failure is logged with its reason | web/__init__.py |
| 10 | Medium | Phones switching Wi-Fi/mobile data were signed out (`session_protection="strong"`) | `basic` (cookies remain HttpOnly/SameSite) | web/__init__.py |
| 11 | Medium | Duplicate sign-up race returned 500 | `IntegrityError` handled | auth.py |
| 12 | Medium | Activity log grew without limit; no password-change throttle | `ACTIVITY_RETENTION_DAYS` (default 365) trimmed by `purge-expired`; 10/hour limit on password change | services.py, config.py, auth.py |
| 13 | Medium | Download responses cacheable by shared caches | `Cache-Control: private, no-store` everywhere | security.py |
| 14 | Low (UX) | Failed job message shown twice; stuck "Processing…" button after Back; silent drop of files over the limit; "True"/"Every" in job details; login prompt styled as an error | Fixed each | main.py, app.js, job_detail.html, web/__init__.py |
| 15 | Low (UX/a11y) | Tables hid actions behind horizontal scroll on phones; empty table header; unlabeled meters; truncated names without tooltip | Stacked-card tables ≤720 px, `sr-only` header, `aria-label`s, `title`s | templates, style.css |
| 16 | Low | pypdf positional-argument deprecation; unused import; reproducibility | Keyword arguments; import removed; `constraints.txt` of tested versions; gunicorn `--max-requests`; hardened compose (read-only FS, no capabilities, memory/pids limits) | core.py, web/cli.py, Dockerfile, docker-compose.yml |
| 17 | Test infra | Fixture leaked Flask-Login cache between clients | (from the earlier engagement) | conftest.py |

## Verified OK (no change needed)
SQL injection (ORM only; LIKE wildcards escaped), XSS (autoescape; strict CSP, no inline code; file names sanitised), CSRF on every POST, open-redirect, session fixation, path traversal in uploads/static/download, IDOR (other users' jobs → 404), role checks, last-admin protection, password hashing and policy, account lock-out, upload signature/size/count/page limits, secrets (none hard-coded), HSTS/cookie flags in production, 413 handling, no tracebacks or "database locked" in server logs.

## Test evidence (actual runs)
| Run | Result |
|---|---|
| SQLite, system Python, deprecations as errors | 131 passed |
| SQLite, version-locked venv (`constraints.txt`) | 131 passed |
| PostgreSQL 16 + SQLAlchemy 2.1.9 | 131 passed |
| PostgreSQL 16 + SQLAlchemy 2.0.58 | 131 passed |
| Coverage | 94 % |
| ruff (E,F,W,B,UP,S,SIM) | clean |
| pip-audit on locked versions | no known vulnerabilities |
| Live gunicorn probes | 29/30; the 30th (per-IP login throttle) is a documented per-worker limit — 429s start at attempt 20 with 2 workers; now warned about at start-up and documented |
| 24 concurrent jobs, 2 workers | all succeeded, no errors in logs |
| Large inputs | 3000-page split 0.4 s; 30 MB upload 0.5 s; 2×1000-page merge 0.4 s; 60 MB upload rejected (413) in ≤1 s |
| Browser (Chromium) | 47/47: all workflows, 375/768/1280 px without horizontal scroll, light+dark, axe WCAG 2 A/AA clean on all 17 page/theme combinations, no console or CSP errors |

## Not verified / remaining
- **Docker image build and container run** (no Docker daemon in the audit sandbox). Compose file syntax was validated; entrypoint and gunicorn were run directly.
- Redis rate-limit storage, HTTPS termination (nginx/Caddy), Safari/Firefox, screen readers, e-mail (not part of the app).
- Per-worker rate limits unless Redis is configured (account lock-out is DB-backed and always applies).
- Account lock-out can be abused to lock a known e-mail for 15 minutes (standard trade-off; admins can unlock).
- Processing is synchronous; a crafted PDF can occupy a worker up to the 120 s timeout (mitigated by size/page limits, container memory limit, `--max-requests`). A job queue is the next step for heavy public use.
- No password-reset e-mail, no 2FA, no self-service account deletion (admins can disable accounts; `flask set-password` resets passwords).
- Load tested only to 24 concurrent jobs.
