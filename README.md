# Meeting Panel

A minimal admin-only meeting scheduling web app built with Python Flask and SQLite.

## Project Structure

- `app.py` — Flask app, SQLite helpers (`meetings`, `participants`, and `meeting_participants` tables), single-password admin auth, dashboard, meeting create/edit/duplicate/cancel/detail/ICS download, and participant CRUD + CSV import routes.
- `templates/base.html` — Shared page layout, header, and flash messages.
- `templates/login.html` — Single-password admin login page.
- `templates/dashboard.html` — Admin dashboard listing upcoming meetings (hiding cancelled meetings in a collapsed section) with Edit, Duplicate, and Cancel actions.
- `templates/meeting_form.html` — Shared Create, Edit, and Duplicate meeting form with type, duration, platform, link, agenda, and participant checkboxes.
- `templates/meeting_detail.html` — Meeting detail page with cancellation status banner, Edit/Duplicate/Cancel actions, auto-generated English announcement post, Copy Post button, Download ICS button (with 1-day and 30-minute `VALARM` reminders), and per-participant WhatsApp (`wa.me`) and Email (`mailto:`) links.
- `templates/participants_list.html` — List of participants with notification toggles and edit/delete links.
- `templates/participant_form.html` — Add/edit participant form.
- `templates/participant_delete.html` — Delete confirmation page.
- `templates/participants_import.html` — CSV upload page for bulk importing participants.
- `static/style.css` — Minimal styling.
- `requirements.txt` — Python dependencies.

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Optional: override the default password (admin123) and secret key
export ADMIN_PASSWORD="your-strong-password"
export SECRET_KEY="your-random-secret-key"

python app.py
```

Open `http://127.0.0.1:5000` in your browser and log in with the admin password.
