# Meeting Panel

A minimal admin-only meeting scheduling web app built with Python Flask and SQLite.

## Project Structure

- `app.py` — Flask app, `.env` loader, `Flask-Login` multi-admin auth, CSRF (`Flask-WTF`), login rate limiting (`Flask-Limiter`), security headers, `/healthz`, `/admins`, `/audit-log`, dashboard, meeting CRUD/cancel/detail, ICS & PNG poster downloads, Gmail SMTP + Telegram Bot API sending, and participant CRUD + CSV import.
- `db.py` — Portable SQLAlchemy Core database layer supporting PostgreSQL (`DATABASE_URL`) in production and SQLite (`DATABASE_PATH`) locally (`meetings`, `participants`, `meeting_participants`, `admins`, `audit_logs`, `reminders_sent`).
- `.env.example` — Template for local environment variables (`DATABASE_URL`, `DATABASE_PATH`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `ADMIN_PASSWORD_HASH`, `SECRET_KEY`, `GMAIL_USER`, `GMAIL_APP_PASSWORD`, `TELEGRAM_BOT_TOKEN`). Copy to `.env` (which is ignored by git).
- `render.yaml` & `.python-version` — Render Blueprint (`/healthz`, gunicorn timeout, Python 3.12).
- `static/js/app.js` & `static/style.css` — Externalized client JS (strict CSP) and styling.
- `templates/` — Jinja templates including `login.html`, `dashboard.html`, `meeting_form.html`, `meeting_detail.html`, `participants_*.html`, `admins.html`, `audit_log.html`, and `error.html`.
- `requirements.txt` & `requirements-dev.txt` — Runtime and dev/CI dependencies.
- `tests/` — Automated `pytest` suite (`conftest.py`, `test_app.py`).
- `AGENTS.md` & `.agents/skills/run-tests/` — Repository conventions and reusable test-runner skill.
- `.github/` — GitHub Actions CI (`ci.yml`), Gitleaks secret scanning (`gitleaks.yml`), and Dependabot (`dependabot.yml`).

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Copy .env.example to .env and set GMAIL_USER, GMAIL_APP_PASSWORD,
# TELEGRAM_BOT_TOKEN, ADMIN_PASSWORD (or ADMIN_PASSWORD_HASH), and SECRET_KEY
cp .env.example .env

python app.py
```

## Testing & Quality Checks

```bash
bash .agents/skills/run-tests/scripts/test.sh
```

This runs `ruff check`, `pytest --cov=app --cov-fail-under=70`, and `bandit` locally (matching GitHub Actions CI).
