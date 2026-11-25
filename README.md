# PDF Merger

A command-line toolkit to **merge, split, extract and rotate PDF files**, written in Python with [pypdf](https://pypdf.readthedocs.io/). It validates every input, never overwrites your files by accident, and handles password-protected PDFs.

## Features

- **Merge** PDFs in the order you give, with a **bookmark for each source file**.
- **Pick pages while merging** – `report.pdf:1-3` takes only pages 1 to 3.
- **Merge a whole folder** in natural order (`file2.pdf` comes before `file10.pdf`).
- **Split** a PDF into parts of N pages each.
- **Extract** chosen pages, including reordering (`3,1` gives page 3 then page 1).
- **Rotate** all or selected pages by 90, 180 or 270 degrees.
- **Info** command showing page count, page size, file size and metadata.
- **Safe by default** – refuses to overwrite files (use `--force`) and never lets the output replace an input.
- **Encrypted PDFs** supported; clear errors for wrong passwords, missing files and corrupt PDFs. Passwords can be typed hidden (`--ask-password`) or read from the `PDF_MERGER_PASSWORD` variable, so they stay out of shell history.
- **Atomic writes** – output is written to a temp file and renamed, so a failure never leaves a half-written PDF.
- **`--max-pages N`** safety limit on how large an output may get.
- **131 automated tests** (library, CLI and web app).
- **Web app** (optional): accounts, roles, job history, admin area, activity log – see [Web app](#web-app).

## Tech Stack

Python · pypdf

## Getting Started

```bash
git clone https://github.com/shifafaheem05-lgtm/pdf-merger.git
cd pdf-merger

python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # macOS / Linux

pip install -r requirements.txt
# optional: install the `pdf-merger` command
pip install .
```

## Usage

```bash
# Merge files in order
python -m pdf_merger merge a.pdf b.pdf c.pdf -o merged.pdf

# Merge only some pages: all of a.pdf, page 1 of b.pdf, pages 2-3 of c.pdf
python -m pdf_merger merge a.pdf b.pdf:1 c.pdf:2-3 -o merged.pdf

# Merge every PDF in a folder
python -m pdf_merger merge-folder my_scans/ -o all_scans.pdf

# Split into 2-page parts (created in split_output/)
python -m pdf_merger split merged.pdf --every 2

# Extract pages 1-3 and 7
python -m pdf_merger extract merged.pdf -p 1-3,7 -o selected.pdf

# Rotate page 1 by 90 degrees clockwise
python -m pdf_merger rotate merged.pdf -r 90 -p 1 -o rotated.pdf

# Show information
python -m pdf_merger info merged.pdf
```

Page ranges (spaces allowed, ASCII digits only): `5` (one page), `2-4` (range), `7-` (page 7 to the end), `-3` (start to page 3), `all`.
Add `--force` to overwrite an existing output file.

Password-protected PDFs: use `--ask-password` (hidden prompt), set `PDF_MERGER_PASSWORD`, or pass `--password SECRET` (convenient, but visible in shell history and process lists). **Outputs are never encrypted**, so a warning is printed when an encrypted input is used.

### Example output

```
$ python -m pdf_merger merge report.pdf invoice.pdf:1 notes.pdf:2-3 -o combined.pdf
Merged 3 files (5 pages) into combined.pdf
```

### Use it from Python

```python
from pdf_merger import merge, extract

merge(["a.pdf", "b.pdf"], "merged.pdf")
extract("merged.pdf", "first_two.pdf", "1-2")
```

## Web app

A multi-user web version built on the same library (Flask, SQLAlchemy, server-rendered pages – no JavaScript required except for reordering files).

**Features:** sign-up/sign-in, administrator and user roles, merge/split/extract/rotate with downloads, per-user job history (search, filter, sort, pagination, CSV export), automatic expiry of results, storage quota, admin overview (users, jobs, storage, 7-day chart), user management (add, disable, promote, unlock), searchable activity log with CSV export.

### Run locally

```bash
pip install -r requirements-web.txt      # exact tested versions: add  -c constraints.txt
export FLASK_APP=wsgi:app            # Windows: set FLASK_APP=wsgi:app
flask db upgrade -d migrations       # creates instance/app.db (run again after every update: new migrations add tables)
flask create-admin                   # prompts for email, name, password
flask run                            # http://127.0.0.1:5000  (development mode)
```

### Deploy (Docker + HTTPS reverse proxy)

1. `cp .env.example .env`, then set `SECRET_KEY` (`python -c "import secrets;print(secrets.token_hex(32))"`). Keep `COOKIE_SECURE=true`, set `PROXY_HOPS=1`.
2. `docker compose up -d --build` – migrations run automatically on start; data lives in the `pdfdata` volume.
3. `docker compose exec web flask create-admin` to create the first administrator.
4. Put nginx or Caddy in front for HTTPS (proxy to `127.0.0.1:8000`, allow request bodies of at least `MAX_UPLOAD_MB`). The app refuses to start in production without a strong `SECRET_KEY`.
5. Run `flask purge-expired` daily (cron / scheduler) to delete expired result files. Back up the volume (database + `storage/`).
6. Reverse proxy settings that matter (nginx example):
   ```nginx
   location / {
       client_max_body_size 55m;                 # a little above MAX_UPLOAD_MB
       proxy_pass http://127.0.0.1:8000;
       proxy_set_header Host $host;              # CSRF checks compare the Referer with this host
       proxy_set_header X-Forwarded-For $remote_addr;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_read_timeout 130s;                  # gunicorn --timeout is 120 s
   }
   ```
   If forms fail with "session expired" in a loop, the proxy is not passing `Host`/`X-Forwarded-Proto`; the exact reason is logged as `CSRF check failed`.
7. Rate limits are per worker unless `RATELIMIT_STORAGE_URI` points to Redis (the app warns about this at start-up). Account lock-out after repeated failed logins is stored in the database and always applies.
8. Health check: `GET /healthz`. Scale beyond one machine: use PostgreSQL (`pip install -r requirements-postgres.txt`, or build with `--build-arg WITH_POSTGRES=1`; `DATABASE_URL=postgresql://user:pass@host/db`), shared storage for `STORAGE_DIR`, and Redis for `RATELIMIT_STORAGE_URI`.

Without Docker: `gunicorn wsgi:app -b 127.0.0.1:8000 --workers 2 --timeout 120` with the same environment variables (see `.env.example`), after `flask db upgrade -d migrations`.

Admin CLI: `flask create-admin`, `flask set-password --email ...`, `flask purge-expired`.

### Web tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests -q --cov=pdf_merger
```

Details, security notes and limitations: [docs/REPORT.md](docs/REPORT.md).

## Run the tests

```bash
python -m unittest discover -s tests -t .
```

## Project Structure

```
pdf_merger/
├── core.py       page-range parser and all PDF operations
├── cli.py        command-line interface
├── __main__.py   enables: python -m pdf_merger
└── web/          Flask app: config, models, auth, main (jobs), admin, services, security, templates/, static/
migrations/       Alembic database migrations
tests/            library + CLI tests; tests/web/ for the web app
wsgi.py, Dockerfile, docker-compose.yml, .env.example
```

## How It Works

1. `parse_page_ranges` converts text like `1-3,7` into 0-based page indexes and rejects invalid input (page 0, backwards ranges, pages that do not exist).
2. `open_pdf` checks the file exists, is a PDF, and unlocks it when a password is needed.
3. Operations copy the chosen pages into a new `PdfWriter` and save it, so the original files are never modified.

## Limitations

Merging keeps pages as they are – it does not compress files or merge form fields. Very large PDFs are processed in memory.

## Future Improvements

Page-number stamping, PDF compression, background job queue for very large files, e-mail based password reset.

## Author

**Shifa Faheem** – [GitHub](https://github.com/shifafaheem05-lgtm) · [LinkedIn](https://www.linkedin.com/in/shifa-faheem-dev)

Released under the [MIT License](LICENSE).


## Sessions
Signing out, changing a password, disabling a user or `flask set-password` ends the matching server-side login sessions; copied cookies stop working. See `docs/QA_REPORT.md` for the independent QA results and known limitations.
