# Independent QA report

Scope: the hosted web app (Flask, SQLite and PostgreSQL), the CLI/library, deployment files.
Method: black-box HTTP harness (148 checks), real-browser run with Playwright + axe-core (39 checks),
hostile-input probes, PostgreSQL stop/restart test, plus the pytest suite (199 tests, SQLite and PostgreSQL).
Only items that were actually executed are listed as passed.

## Failed on first contact (all reproduced, all fixed, all re-tested)
| # | Problem a user would hit | Fix |
|---|---|---|
| 1 | Garbage e-mails such as `<svg/onload=…>@x.com`, `a..b@x.com` were accepted at sign-up | stricter validation |
| 2 | A failed login emptied the e-mail field | e-mail kept (never the password) |
| 3 | Typing `/logout` or another POST-only address showed a raw Werkzeug 405 page | branded page for all HTTP errors |
| 4 | "Sign out" did not really end the session: a copied cookie still worked; changing the password left other devices signed in | server-side revocable sessions (`login_sessions`); logout, password change, disable-user, CLI `set-password` end them; idle expiry enforced on the server |
| 5 | New password could equal the current one | rejected |
| 6 | Arabic/Chinese/emoji/accented file names were mangled to `_` | Unicode kept; CR/LF, bidi overrides, quotes, path parts stripped; length capped |
| 7 | 400-character file name could overflow DB columns / 500 | capped, tested |
| 8 | Huge ids (`/jobs/99999999999999999999`) and page numbers gave 500 on PostgreSQL | bounded routes → 404; page clamp |
| 9 | Errors leaked internals (`in_001.pdf`, parser text) | plain-language messages naming the user's own file, with a page-list example |
| 10 | Password-protected PDF: unclear what to do | message points to the password field |
| 11 | Failed job page was a dead end | "Try again" / "Do another" links |
| 12 | After a validation error the file input is empty and the user was not told | message says to choose the file again; other fields kept |
| 13 | Result file removed from disk: job page offered a download that 404'd | page explains it is gone, offers "Run it again" |
| 14 | Expired results could still be downloaded | availability check includes expiry |
| 15 | Times shown in UTC only | `<time>` converted to the visitor's zone, UTC fallback without JS |
| 16 | Long file names broke the mobile layout; no favicon (404 on every page); dark-mode controls | CSS fixes, favicon, `color-scheme` |
| 17 | Database restart → first request 500 | `pool_pre_ping` |
| 18 | Database down → raw 500 / error page needing the DB; a failed CSRF check during an outage returned 500 | standalone 503 page with `Retry-After`; CSRF handler guarded |

## Passed (executed)
- Registration, login, logout, wrong/empty/oversized/NUL/Unicode inputs, SQL-injection-style and XSS strings (escaped, no 500).
- Lockout after repeated failures and unlock by admin; disabled user signed out immediately.
- CSRF required on every POST; open-redirect attempts rejected; cross-user access to jobs/downloads returns 404.
- Merge/split/extract/rotate with valid and invalid inputs, corrupt, empty, non-PDF, encrypted, wrong-password, oversized, many-file uploads; double-click submit; back/forward navigation; deleting a job twice.
- Admin pages, user creation, role change, search with SQL/LIKE metacharacters, CSV export with formula-injection guard.
- Keyboard-only navigation, axe-core (no violations on the pages tested), 375 px width without horizontal scroll, Escape closes the mobile menu.
- Test suite: 199 passed on SQLite (SQLAlchemy 2.0 and 2.1) and 199 passed on PostgreSQL 16; `flask db check` reports no drift; migration upgrades an existing database.
- Database stopped/restarted/stopped: app recovers without restart; no internals in pages.

## Not tested / known limitations
- The Docker image and compose file were never built or run here (no Docker daemon available).
- Firefox, Safari, real phones and screen readers (only Chromium + axe-core).
- Behind a real TLS reverse proxy: HTTPS-only cookies/CSRF Referer check were only exercised with unit tests and header simulation.
- Rate limiting is per gunicorn worker (in-memory); a shared limit needs `RATELIMIT_STORAGE_URI=redis://…`, which was not tested.
- Very large uploads (≥ 40 MB) work, but there is no upload progress bar; a slow connection looks idle.
- Load/concurrency beyond a few parallel requests; PDFs with thousands of pages were not benchmarked.
- E-mail delivery does not exist (no password reset by e-mail): a forgotten password needs an admin or `flask set-password`.
- Uploaded files are not virus-scanned.
- `ruff` with a very strict rule set still reports style/type-annotation findings (old-style typing, broad `except` in two defensive spots); no correctness (`F`, `B` except one `zip` strictness note) findings.
