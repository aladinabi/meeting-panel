"""
Admin-only Meeting Scheduling Web App

This file sets up:
1. The Flask application and configuration.
2. SQLite database connection and table initialization (meetings, participants, join table).
3. Single-password admin authentication using Flask sessions.
4. Basic routes for login, logout, and the meetings dashboard.
5. Meeting creation route and validation helpers.
6. Participant management routes (list, add, edit, delete, and CSV import).
"""

import csv
from functools import wraps
import hmac
import io
import os
import sqlite3

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

# ---------------------------------------------------------------------------
# 1. Flask Application Setup & Configuration
# ---------------------------------------------------------------------------

app = Flask(__name__)

# Secret key used by Flask to sign session cookies.
# Override this with a strong random value via the SECRET_KEY env var in production.
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")

# Single password required for admin login.
# Override via the ADMIN_PASSWORD env var before deploying.
app.config["ADMIN_PASSWORD"] = os.environ.get("ADMIN_PASSWORD", "admin123")

# Path to the SQLite database file stored inside the project directory.
app.config["DATABASE"] = os.path.join(app.root_path, "meetings.db")

# Restrict session cookies to same-site requests by default.
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# Allowed options for the Create Meeting form.
MEETING_TYPES = ["Session", "Webinar", "Meeting", "Training Class"]
MEETING_DURATIONS = [30, 45, 60, 120]
DEFAULT_PLATFORM = "Google Meet"


# ---------------------------------------------------------------------------
# 2. SQLite Database Helpers
# ---------------------------------------------------------------------------

def get_db():
    """Open a SQLite connection for the current request, reusing it if already open."""
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        # Return rows that behave like dictionaries (access columns by name).
        g.db.row_factory = sqlite3.Row
        # Enforce foreign key constraints (e.g., ON DELETE CASCADE).
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    """Automatically close the database connection when the request ends."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    """Create the database tables if they do not already exist."""
    db = get_db()

    # Core meetings table storing schedule details, agenda, and meeting link.
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS meetings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            meeting_type TEXT NOT NULL DEFAULT 'Meeting',
            title TEXT NOT NULL,
            meeting_date TEXT NOT NULL,
            meeting_time TEXT NOT NULL,
            duration INTEGER NOT NULL DEFAULT 60,
            agenda TEXT DEFAULT '',
            platform TEXT NOT NULL DEFAULT 'Google Meet',
            meeting_link TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    # Upgrade existing scaffold databases by adding any new columns missing from meetings.
    existing_columns = {
        row["name"] for row in db.execute("PRAGMA table_info(meetings)").fetchall()
    }
    required_columns = {
        "meeting_type": "TEXT NOT NULL DEFAULT 'Meeting'",
        "duration": "INTEGER NOT NULL DEFAULT 60",
        "agenda": "TEXT DEFAULT ''",
        "platform": "TEXT NOT NULL DEFAULT 'Google Meet'",
        "meeting_link": "TEXT DEFAULT ''",
    }
    for column_name, column_def in required_columns.items():
        if column_name not in existing_columns:
            db.execute(f"ALTER TABLE meetings ADD COLUMN {column_name} {column_def}")

    # Participants who can be invited to meetings and notified via email or WhatsApp.
    # notify_email and notify_whatsapp store booleans as 1 (on) or 0 (off).
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS participants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            whatsapp_number TEXT DEFAULT '',
            email TEXT DEFAULT '',
            notify_email INTEGER NOT NULL DEFAULT 0,
            notify_whatsapp INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    # Join table linking each meeting to its selected participants.
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS meeting_participants (
            meeting_id INTEGER NOT NULL,
            participant_id INTEGER NOT NULL,
            PRIMARY KEY (meeting_id, participant_id),
            FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE,
            FOREIGN KEY (participant_id) REFERENCES participants(id) ON DELETE CASCADE
        )
        """
    )
    db.commit()


@app.cli.command("init-db")
def init_db_command():
    """CLI command (`flask --app app init-db`) to initialize the SQLite database."""
    init_db()
    print("Initialized the SQLite database.")


# ---------------------------------------------------------------------------
# 3. Authentication Helper
# ---------------------------------------------------------------------------

def login_required(view):
    """Decorator that redirects unauthenticated users to the admin login page."""
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped_view


# ---------------------------------------------------------------------------
# 4. Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    """Redirect logged-in admins to the dashboard, and everyone else to login."""
    if session.get("is_admin"):
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    """Render the admin login form and verify the submitted password."""
    # If already logged in, go straight to the dashboard.
    if session.get("is_admin"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        entered_password = request.form.get("password", "")
        expected_password = app.config["ADMIN_PASSWORD"]

        # Use constant-time comparison to avoid timing attacks.
        if hmac.compare_digest(entered_password, expected_password):
            session.clear()
            session["is_admin"] = True
            return redirect(url_for("dashboard"))

        flash("Invalid admin password. Please try again.", "error")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    """Log out the admin by clearing the session cookie."""
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    """Display the admin dashboard with all scheduled meetings and their participants."""
    db = get_db()

    # Fetch all meetings ordered chronologically.
    meetings = db.execute(
        """
        SELECT
            id,
            meeting_type,
            title,
            meeting_date,
            meeting_time,
            duration,
            agenda,
            platform,
            meeting_link
        FROM meetings
        ORDER BY meeting_date ASC, meeting_time ASC, id ASC
        """
    ).fetchall()

    # Fetch linked participant names in one query and group them by meeting ID.
    participant_rows = db.execute(
        """
        SELECT mp.meeting_id, p.name
        FROM meeting_participants mp
        JOIN participants p ON p.id = mp.participant_id
        ORDER BY p.name COLLATE NOCASE ASC
        """
    ).fetchall()

    participants_by_meeting = {}
    for row in participant_rows:
        participants_by_meeting.setdefault(row["meeting_id"], []).append(row["name"])

    return render_template(
        "dashboard.html",
        meetings=meetings,
        participants_by_meeting=participants_by_meeting,
    )


# ---------------------------------------------------------------------------
# 5. Meeting Creation Helpers & Routes
# ---------------------------------------------------------------------------

def parse_meeting_form(form):
    """Extract and validate fields submitted from the Create Meeting form."""
    meeting_type = form.get("meeting_type", "").strip()
    title = form.get("title", "").strip()
    meeting_date = form.get("meeting_date", "").strip()
    meeting_time = form.get("meeting_time", "").strip()
    raw_duration = form.get("duration", "").strip()
    agenda = form.get("agenda", "").strip()
    platform = form.get("platform", "").strip() or DEFAULT_PLATFORM
    meeting_link = form.get("meeting_link", "").strip()

    # Convert selected participant checkbox values into integer IDs.
    selected_participant_ids = []
    for raw_id in form.getlist("participant_ids"):
        try:
            selected_participant_ids.append(int(raw_id))
        except ValueError:
            continue

    try:
        duration = int(raw_duration)
    except ValueError:
        duration = None

    data = {
        "meeting_type": meeting_type or "Meeting",
        "title": title,
        "meeting_date": meeting_date,
        "meeting_time": meeting_time,
        "duration": duration if duration in MEETING_DURATIONS else 60,
        "agenda": agenda,
        "platform": platform,
        "meeting_link": meeting_link,
        "participant_ids": selected_participant_ids,
    }

    if meeting_type not in MEETING_TYPES:
        return data, "Please select a valid meeting type."
    if not title:
        return data, "Meeting title is required."
    if not meeting_date:
        return data, "Meeting date is required."
    if not meeting_time:
        return data, "Meeting time is required."
    if duration not in MEETING_DURATIONS:
        return data, "Please select a valid meeting duration."

    return data, None


@app.route("/meetings/create", methods=["GET", "POST"])
@login_required
def create_meeting():
    """Render the Create Meeting form and save a new meeting with selected participants."""
    db = get_db()

    # Load all participants so the admin can pick attendees with checkboxes.
    participants = db.execute(
        """
        SELECT id, name, whatsapp_number, email
        FROM participants
        ORDER BY name COLLATE NOCASE ASC, id ASC
        """
    ).fetchall()

    # Default values shown when opening the Create Meeting form.
    meeting = {
        "meeting_type": "Meeting",
        "title": "",
        "meeting_date": "",
        "meeting_time": "",
        "duration": 60,
        "agenda": "",
        "platform": DEFAULT_PLATFORM,
        "meeting_link": "",
        "participant_ids": [],
    }

    if request.method == "POST":
        meeting, error = parse_meeting_form(request.form)
        if error:
            flash(error, "error")
        else:
            # Insert the meeting record first to obtain its new ID.
            cursor = db.execute(
                """
                INSERT INTO meetings (
                    meeting_type,
                    title,
                    meeting_date,
                    meeting_time,
                    duration,
                    agenda,
                    platform,
                    meeting_link
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    meeting["meeting_type"],
                    meeting["title"],
                    meeting["meeting_date"],
                    meeting["meeting_time"],
                    meeting["duration"],
                    meeting["agenda"],
                    meeting["platform"],
                    meeting["meeting_link"],
                ),
            )
            meeting_id = cursor.lastrowid

            # Only link participant IDs that currently exist in the participants table.
            valid_participant_ids = {p["id"] for p in participants}
            for participant_id in meeting["participant_ids"]:
                if participant_id in valid_participant_ids:
                    db.execute(
                        """
                        INSERT OR IGNORE INTO meeting_participants (
                            meeting_id, participant_id
                        )
                        VALUES (?, ?)
                        """,
                        (meeting_id, participant_id),
                    )

            db.commit()
            flash(f"Created meeting '{meeting['title']}'.", "success")
            return redirect(url_for("dashboard"))

    return render_template(
        "meeting_form.html",
        meeting=meeting,
        participants=participants,
        meeting_types=MEETING_TYPES,
        meeting_durations=MEETING_DURATIONS,
    )


# ---------------------------------------------------------------------------
# 6. Participant Helpers & Routes
# ---------------------------------------------------------------------------

def get_participant_or_404(participant_id):
    """Fetch a single participant by ID or return a 404 Not Found error."""
    db = get_db()
    participant = db.execute(
        """
        SELECT id, name, whatsapp_number, email, notify_email, notify_whatsapp
        FROM participants
        WHERE id = ?
        """,
        (participant_id,),
    ).fetchone()
    if participant is None:
        abort(404)
    return participant


def parse_participant_form(form):
    """Extract and validate participant fields submitted from an HTML form."""
    data = {
        "name": form.get("name", "").strip(),
        "whatsapp_number": form.get("whatsapp_number", "").strip(),
        "email": form.get("email", "").strip(),
        # Checkboxes are present in form data only when checked.
        "notify_email": 1 if form.get("notify_email") else 0,
        "notify_whatsapp": 1 if form.get("notify_whatsapp") else 0,
    }
    if not data["name"]:
        return data, "Participant name is required."
    return data, None


def parse_csv_bool(raw_value, default=0):
    """Convert common CSV truthy/falsy strings into 1 or 0."""
    if raw_value is None:
        return default
    cleaned = raw_value.strip().lower()
    if not cleaned:
        return default
    if cleaned in ("1", "true", "yes", "y", "on"):
        return 1
    if cleaned in ("0", "false", "no", "n", "off"):
        return 0
    return default


def normalize_csv_row(row):
    """Normalize CSV column headers so minor naming variations still import cleanly."""
    normalized = {}
    for key, value in row.items():
        if key is None:
            continue
        clean_key = key.strip().lower().replace("-", "_").replace(" ", "_")
        normalized[clean_key] = (value or "").strip()
    return normalized


@app.route("/participants")
@login_required
def list_participants():
    """Display all saved participants ordered alphabetically by name."""
    db = get_db()
    participants = db.execute(
        """
        SELECT id, name, whatsapp_number, email, notify_email, notify_whatsapp
        FROM participants
        ORDER BY name COLLATE NOCASE ASC, id ASC
        """
    ).fetchall()
    return render_template("participants_list.html", participants=participants)


@app.route("/participants/add", methods=["GET", "POST"])
@login_required
def add_participant():
    """Render the add-participant form and save a new participant to SQLite."""
    # Default values for a new participant form.
    participant = {
        "name": "",
        "whatsapp_number": "",
        "email": "",
        "notify_email": 1,
        "notify_whatsapp": 1,
    }

    if request.method == "POST":
        participant, error = parse_participant_form(request.form)
        if error:
            flash(error, "error")
        else:
            db = get_db()
            db.execute(
                """
                INSERT INTO participants (
                    name, whatsapp_number, email, notify_email, notify_whatsapp
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    participant["name"],
                    participant["whatsapp_number"],
                    participant["email"],
                    participant["notify_email"],
                    participant["notify_whatsapp"],
                ),
            )
            db.commit()
            flash(f"Added participant '{participant['name']}'.", "success")
            return redirect(url_for("list_participants"))

    return render_template(
        "participant_form.html",
        mode="add",
        participant=participant,
    )


@app.route("/participants/<int:participant_id>/edit", methods=["GET", "POST"])
@login_required
def edit_participant(participant_id):
    """Render the edit form for an existing participant and save updates."""
    existing = get_participant_or_404(participant_id)
    participant = dict(existing)

    if request.method == "POST":
        participant, error = parse_participant_form(request.form)
        participant["id"] = participant_id
        if error:
            flash(error, "error")
        else:
            db = get_db()
            db.execute(
                """
                UPDATE participants
                SET name = ?,
                    whatsapp_number = ?,
                    email = ?,
                    notify_email = ?,
                    notify_whatsapp = ?
                WHERE id = ?
                """,
                (
                    participant["name"],
                    participant["whatsapp_number"],
                    participant["email"],
                    participant["notify_email"],
                    participant["notify_whatsapp"],
                    participant_id,
                ),
            )
            db.commit()
            flash(f"Updated participant '{participant['name']}'.", "success")
            return redirect(url_for("list_participants"))

    return render_template(
        "participant_form.html",
        mode="edit",
        participant=participant,
    )


@app.route("/participants/<int:participant_id>/delete", methods=["GET", "POST"])
@login_required
def delete_participant(participant_id):
    """Show a delete confirmation page and remove the participant on POST."""
    participant = get_participant_or_404(participant_id)

    if request.method == "POST":
        db = get_db()
        db.execute("DELETE FROM participants WHERE id = ?", (participant_id,))
        db.commit()
        flash(f"Deleted participant '{participant['name']}'.", "info")
        return redirect(url_for("list_participants"))

    return render_template("participant_delete.html", participant=participant)


@app.route("/participants/import", methods=["GET", "POST"])
@login_required
def import_participants():
    """Upload a CSV file and bulk-insert participants into SQLite."""
    if request.method == "POST":
        uploaded_file = request.files.get("csv_file")
        if not uploaded_file or not uploaded_file.filename:
            flash("Please choose a CSV file to upload.", "error")
            return render_template("participants_import.html")

        try:
            # utf-8-sig automatically strips a UTF-8 BOM if exported from Excel.
            content = uploaded_file.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            flash("Could not read file. Please upload a UTF-8 encoded CSV file.", "error")
            return render_template("participants_import.html")

        reader = csv.DictReader(io.StringIO(content))
        if not reader.fieldnames:
            flash("The uploaded CSV file is empty or missing headers.", "error")
            return render_template("participants_import.html")

        # Check that a 'name' header is present (ignoring case/spaces).
        normalized_headers = {
            h.strip().lower().replace("-", "_").replace(" ", "_")
            for h in reader.fieldnames
            if h is not None
        }
        if "name" not in normalized_headers:
            flash("CSV file must include a 'name' column.", "error")
            return render_template("participants_import.html")

        imported_count = 0
        skipped_count = 0
        db = get_db()

        for raw_row in reader:
            row = normalize_csv_row(raw_row)
            name = row.get("name", "")
            if not name:
                skipped_count += 1
                continue

            whatsapp_number = (
                row.get("whatsapp_number")
                or row.get("whatsapp")
                or row.get("phone")
                or ""
            )
            email = row.get("email", "")

            # Read toggle columns if provided; otherwise enable when contact info exists.
            raw_notify_email = row.get("notify_email", row.get("notify_by_email"))
            raw_notify_whatsapp = row.get("notify_whatsapp", row.get("notify_by_whatsapp"))

            notify_email = parse_csv_bool(raw_notify_email, default=1 if email else 0)
            notify_whatsapp = parse_csv_bool(
                raw_notify_whatsapp, default=1 if whatsapp_number else 0
            )

            db.execute(
                """
                INSERT INTO participants (
                    name, whatsapp_number, email, notify_email, notify_whatsapp
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (name, whatsapp_number, email, notify_email, notify_whatsapp),
            )
            imported_count += 1

        db.commit()

        if skipped_count:
            flash(
                f"Imported {imported_count} participant(s). Skipped {skipped_count} row(s) without a name.",
                "success",
            )
        else:
            flash(f"Imported {imported_count} participant(s).", "success")
        return redirect(url_for("list_participants"))

    return render_template("participants_import.html")


# ---------------------------------------------------------------------------
# 7. Application Startup
# ---------------------------------------------------------------------------

# Ensure the SQLite database and tables exist when the app is loaded.
with app.app_context():
    init_db()

if __name__ == "__main__":
    # Start the Flask development server on http://127.0.0.1:5000
    app.run(debug=True)
