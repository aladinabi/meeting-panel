# Meeting Panel

A minimal admin-only meeting scheduling web app built with Python Flask and SQLite.

## Project Structure

- `app.py` — Flask app, `.env` loader, SQLite helpers (`meetings`, `participants`, and `meeting_participants` tables), single-password admin auth, dashboard, meeting create/edit/duplicate/cancel/detail, ICS & 1080x1080 PNG poster downloads, Gmail SMTP email + Telegram Bot API sending, and participant CRUD + CSV import routes.
- `.env.example` — Template for local environment variables (`GMAIL_USER`, `GMAIL_APP_PASSWORD`, `TELEGRAM_BOT_TOKEN`, `ADMIN_PASSWORD`, `ADMIN_PASSWORD_HASH`, `SECRET_KEY`, `DATABASE_PATH`). Copy to `.env` (which is ignored by git).
- `templates/base.html` — Shared page layout, header, and flash messages.
- `templates/login.html` — Single-password admin login page.
- `templates/dashboard.html` — Admin dashboard listing upcoming meetings (hiding cancelled meetings in a collapsed section) with Edit, Duplicate, and Cancel actions.
- `templates/meeting_form.html` — Shared Create, Edit, and Duplicate meeting form with type, duration, platform (`Google Meet` default with manual link, or `Jitsi Meet` with auto-generated link), agenda, and participant checkboxes.
- `templates/meeting_detail.html` — Meeting detail page with cancellation status banner, Edit/Duplicate/Cancel actions, Download Poster (1080x1080 PNG) and Download ICS buttons, auto-generated English announcement post with Copy Post, Send to All and Send Poster actions (Gmail SMTP + Telegram Bot API) with per-person per-channel Sent/Failed status, and per-participant WhatsApp (`wa.me`) and Email (`mailto:`) links.
- `templates/participants_list.html` — List of participants with notification toggles and edit/delete links.
- `templates/participant_form.html` — Add/edit participant form.
- `templates/participant_delete.html` — Delete confirmation page.
- `templates/participants_import.html` — CSV upload page for bulk importing participants.
- `static/style.css` — Minimal styling.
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
