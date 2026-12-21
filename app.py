"""
Admin-only Meeting Scheduling Web App

This file sets up:
1. Environment (.env) loading and Flask application configuration.
2. SQLite database connection and table initialization (meetings, participants, join table).
3. Single-password admin authentication using Flask sessions.
4. Basic routes for login, logout, and the meetings dashboard.
5. Meeting create/edit/duplicate/cancel/detail, ICS & PNG poster downloads, and Email + Telegram sending.
6. Participant management routes (list, add, edit, delete, and CSV import).
"""

import csv
import io
import json
import os
import re
import secrets
import smtplib
import ssl
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.parse import quote, urlparse

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None
    ImageDraw = None
    ImageFont = None

from flask import (
    Flask,
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_wtf.csrf import CSRFError, CSRFProtect
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import db as database

# ---------------------------------------------------------------------------
# 1. Environment (.env) & Flask Application Setup
# ---------------------------------------------------------------------------

# Dev-only fallback sentinels (explicitly rejected by validate_production_config in production).
DEFAULT_SECRET_KEY = "dev-secret-change-me"  # nosec B105
DEFAULT_ADMIN_PASSWORD = "admin123"  # nosec B105
DEFAULT_ADMIN_EMAIL = "admin@meeting-panel.local"
MIN_PRODUCTION_SECRET_LENGTH = 16
MIN_PRODUCTION_PASSWORD_LENGTH = 12


def is_production_env(env=None):
    """Return True when running in a production environment (e.g., Render)."""
    source = os.environ if env is None else env
    return (
        bool(source.get("RENDER"))
        or source.get("FLASK_ENV", "").strip().lower() == "production"
    )


def validate_production_config(config, env=None):
    """Fail fast in production if insecure default secrets or weak passwords are used."""
    if not is_production_env(env):
        return

    secret_key = (config.get("SECRET_KEY") or "").strip()
    if (
        not secret_key
        or secret_key == DEFAULT_SECRET_KEY
        or len(secret_key) < MIN_PRODUCTION_SECRET_LENGTH
    ):
        raise RuntimeError(
            "Insecure SECRET_KEY in production. Set a strong random SECRET_KEY "
            f"(at least {MIN_PRODUCTION_SECRET_LENGTH} characters)."
        )

    password_hash = (config.get("ADMIN_PASSWORD_HASH") or "").strip()
    admin_password = config.get("ADMIN_PASSWORD") or ""
    if not password_hash:
        if (
            not admin_password
            or admin_password == DEFAULT_ADMIN_PASSWORD
            or len(admin_password) < MIN_PRODUCTION_PASSWORD_LENGTH
        ):
            raise RuntimeError(
                "Insecure admin password in production. Set ADMIN_PASSWORD_HASH "
                f"or a non-default ADMIN_PASSWORD (at least {MIN_PRODUCTION_PASSWORD_LENGTH} characters)."
            )


def load_env_file(env_path):
    """Load KEY=VALUE settings from a local .env file into os.environ."""
    if not os.path.isfile(env_path):
        return
    with open(env_path, encoding="utf-8") as env_file:
        for raw_line in env_file:
            line = raw_line.strip()
            # Ignore blank lines and comments.
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            # Strip matching surrounding quotes if present.
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key:
                # Keep any value already set in the shell environment.
                os.environ.setdefault(key, value)


# Load secrets such as GMAIL_USER, GMAIL_APP_PASSWORD, and TELEGRAM_BOT_TOKEN from .env (never hard-coded).
load_env_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# Secret key used by Flask to sign session cookies.
# Override this with a strong random value via the SECRET_KEY env var in production.
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", DEFAULT_SECRET_KEY)

# Bootstrap admin credentials (used to seed the initial admin account on first run).
app.config["ADMIN_EMAIL"] = (
    os.environ.get("ADMIN_EMAIL", DEFAULT_ADMIN_EMAIL).strip().lower()
    or DEFAULT_ADMIN_EMAIL
)
app.config["ADMIN_PASSWORD"] = os.environ.get("ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD)
app.config["ADMIN_PASSWORD_HASH"] = os.environ.get("ADMIN_PASSWORD_HASH", "").strip()

# Database configuration: PostgreSQL via DATABASE_URL in production, SQLite locally.
app.config["DATABASE_URL"] = os.environ.get("DATABASE_URL", "").strip()
app.config["DATABASE"] = os.environ.get(
    "DATABASE_PATH", os.path.join(app.root_path, "meetings.db")
)

# Session cookie hardening.
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = is_production_env()
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)
app.config["WTF_CSRF_TIME_LIMIT"] = 3600

# Fail fast if production is misconfigured with default or weak secrets.
validate_production_config(app.config)

# Extensions: CSRF protection, multi-admin login manager, and rate limiter.
csrf = CSRFProtect(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message_category = "info"
limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    storage_uri="memory://",
    default_limits=[],
)

# Gmail SMTP server settings (credentials are always read from GMAIL_USER / GMAIL_APP_PASSWORD).
GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 465

# Telegram Bot API settings (bot token is always read from TELEGRAM_BOT_TOKEN in .env).
TELEGRAM_API_BASE = "https://api.telegram.org"
TELEGRAM_CAPTION_LIMIT = 1024

# Allowed options for the Create Meeting form.
MEETING_TYPES = ["Session", "Webinar", "Meeting", "Training Class"]
MEETING_DURATIONS = [30, 45, 60, 120]
MEETING_PLATFORMS = ["Google Meet", "Jitsi Meet"]
DEFAULT_PLATFORM = "Google Meet"
JITSI_PLATFORM = "Jitsi Meet"

# Server-side field length limits and format patterns.
MAX_TITLE_LENGTH = 200
MAX_AGENDA_LENGTH = 5000
MAX_LINK_LENGTH = 2000
MAX_NAME_LENGTH = 150
MAX_EMAIL_LENGTH = 254
MAX_PHONE_LENGTH = 30
MAX_TELEGRAM_ID_LENGTH = 64

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_ALLOWED_RE = re.compile(r"^[+0-9()\-\s]+$")
TELEGRAM_CHAT_ID_RE = re.compile(r"^(?:-?\d+|@[A-Za-z0-9_]{5,})$")


# ---------------------------------------------------------------------------
# 1b. Security Headers & Error Handlers
# ---------------------------------------------------------------------------

@app.after_request
def apply_security_headers(response):
    """Attach baseline HTTP security headers to every response."""
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'self'",
    )
    return response


@app.errorhandler(CSRFError)
def handle_csrf_error(error):
    """Return a clean 400 response when CSRF validation fails."""
    return render_template(
        "error.html",
        code=400,
        title="Security Check Failed",
        message=error.description or "The form session expired or the CSRF token was invalid. Please go back and try again.",
    ), 400


@app.errorhandler(404)
def handle_not_found(_error):
    """Render a branded 404 Not Found page."""
    return render_template(
        "error.html",
        code=404,
        title="Page Not Found",
        message="The page or record you requested does not exist.",
    ), 404


@app.errorhandler(429)
def handle_rate_limit(_error):
    """Render a friendly 429 Too Many Requests page."""
    return render_template(
        "error.html",
        code=429,
        title="Too Many Attempts",
        message="Too many login attempts from your network. Please wait a minute and try again.",
    ), 429


@app.errorhandler(500)
def handle_server_error(_error):
    """Render a branded 500 Internal Server Error page."""
    return render_template(
        "error.html",
        code=500,
        title="Something Went Wrong",
        message="An unexpected server error occurred. Please try again shortly.",
    ), 500


# ---------------------------------------------------------------------------
# 2. Database Helpers (SQLAlchemy Core — PostgreSQL & SQLite)
# ---------------------------------------------------------------------------

def get_engine():
    """Return the SQLAlchemy Engine for the configured DATABASE_URL or DATABASE path."""
    return database.get_engine(app.config.get("DATABASE_URL"), app.config["DATABASE"])


def get_db():
    """Open a database connection for the current request, reusing it if already open."""
    if "db" not in g:
        g.db = get_engine().connect()
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    """Automatically close the database connection when the request ends."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def ensure_bootstrap_admin():
    """Seed the primary admin account on first boot if the admins table is empty."""
    db = get_db()
    count = db.execute(text("SELECT COUNT(*) FROM admins")).scalar_one()
    if count > 0:
        return

    email = (app.config.get("ADMIN_EMAIL") or DEFAULT_ADMIN_EMAIL).strip().lower()
    password_hash = (app.config.get("ADMIN_PASSWORD_HASH") or "").strip()
    if not password_hash:
        password_hash = generate_password_hash(
            app.config.get("ADMIN_PASSWORD") or DEFAULT_ADMIN_PASSWORD
        )

    db.execute(
        text(
            """
            INSERT INTO admins (email, name, password_hash, is_active)
            VALUES (:email, :name, :password_hash, 1)
            """
        ),
        {"email": email, "name": "Primary Admin", "password_hash": password_hash},
    )
    db.commit()


def init_db():
    """Initialize database tables and ensure at least one admin account exists."""
    database.init_schema(get_engine())
    ensure_bootstrap_admin()


def record_audit(action, target_type="", target_id=None, details="", admin=None):
    """Insert an audit log entry for an admin action."""
    actor = admin if admin is not None else (
        current_user if getattr(current_user, "is_authenticated", False) else None
    )
    admin_id = int(actor.id) if actor is not None else None
    admin_email = actor.email if actor is not None else ""
    db = get_db()
    db.execute(
        text(
            """
            INSERT INTO audit_logs (admin_id, admin_email, action, target_type, target_id, details)
            VALUES (:admin_id, :admin_email, :action, :target_type, :target_id, :details)
            """
        ),
        {
            "admin_id": admin_id,
            "admin_email": admin_email,
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "details": details,
        },
    )


@app.cli.command("init-db")
def init_db_command():
    """CLI command (`flask --app app init-db`) to initialize the database."""
    init_db()
    print("Initialized the database.")


# ---------------------------------------------------------------------------
# 3. Multi-Admin Authentication (Flask-Login)
# ---------------------------------------------------------------------------

class AdminUser(UserMixin):
    """Authenticated admin account backed by the admins table."""

    def __init__(self, row):
        self.id = str(row["id"])
        self.email = row["email"]
        self.name = row["name"]
        self._is_active = bool(row["is_active"])

    @property
    def is_active(self):
        return self._is_active


@login_manager.user_loader
def load_admin_user(user_id):
    """Load an active admin account by ID for Flask-Login."""
    try:
        admin_id = int(user_id)
    except (TypeError, ValueError):
        return None
    db = get_db()
    row = db.execute(
        text(
            """
            SELECT id, email, name, is_active
            FROM admins
            WHERE id = :id AND is_active = 1
            """
        ),
        {"id": admin_id},
    ).mappings().fetchone()
    return AdminUser(row) if row else None


# ---------------------------------------------------------------------------
# 4. Health, Auth, Admin Management, Audit Log & Dashboard Routes
# ---------------------------------------------------------------------------

@app.route("/healthz")
def healthz():
    """Lightweight health check verifying database connectivity."""
    try:
        get_db().execute(text("SELECT 1")).scalar_one()
        return jsonify({"status": "ok"}), 200
    except Exception:
        return jsonify({"status": "error"}), 503


@app.route("/")
def index():
    """Redirect logged-in admins to the dashboard, and everyone else to login."""
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
@limiter.limit("5 per minute; 20 per hour", methods=["POST"])
def login():
    """Render the admin login form and verify email + password."""
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    submitted_email = ""
    if request.method == "POST":
        submitted_email = (request.form.get("email") or "").strip().lower()
        lookup_email = submitted_email or app.config["ADMIN_EMAIL"]
        entered_password = request.form.get("password", "")

        db = get_db()
        row = db.execute(
            text(
                """
                SELECT id, email, name, password_hash, is_active
                FROM admins
                WHERE LOWER(email) = :email
                """
            ),
            {"email": lookup_email},
        ).mappings().fetchone()

        if (
            row
            and row["is_active"]
            and check_password_hash(row["password_hash"], entered_password)
        ):
            user = AdminUser(row)
            login_user(user)
            session.permanent = True
            record_audit("admin.login", "admin", row["id"], f"Signed in as {row['email']}", admin=user)
            db.commit()
            return redirect(url_for("dashboard"))

        flash("Invalid email or password. Please try again.", "error")

    return render_template(
        "login.html",
        submitted_email=submitted_email,
        default_admin_email="" if is_production_env() else app.config["ADMIN_EMAIL"],
    )


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    """Log out the current admin and record the logout event."""
    db = get_db()
    record_audit("admin.logout", "admin", int(current_user.id), f"Signed out {current_user.email}")
    db.commit()
    logout_user()
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


@app.route("/admins")
@login_required
def list_admins():
    """List all admin accounts with management actions."""
    db = get_db()
    admins = db.execute(
        text(
            """
            SELECT id, email, name, is_active, created_at
            FROM admins
            ORDER BY id ASC
            """
        )
    ).mappings().fetchall()
    return render_template("admins.html", admins=admins)


@app.route("/admins/add", methods=["POST"])
@login_required
def add_admin():
    """Create a new admin account with a hashed password."""
    name = strip_header_newlines(request.form.get("name", ""))
    email = strip_header_newlines(request.form.get("email", "")).lower()
    password = request.form.get("password", "")

    if not name or len(name) > MAX_NAME_LENGTH:
        flash("Admin name is required.", "error")
        return redirect(url_for("list_admins"))
    if not email or len(email) > MAX_EMAIL_LENGTH or not EMAIL_RE.match(email):
        flash("Please enter a valid admin email address.", "error")
        return redirect(url_for("list_admins"))
    if len(password) < MIN_PRODUCTION_PASSWORD_LENGTH:
        flash(
            f"Admin password must be at least {MIN_PRODUCTION_PASSWORD_LENGTH} characters.",
            "error",
        )
        return redirect(url_for("list_admins"))

    db = get_db()
    existing = db.execute(
        text("SELECT id FROM admins WHERE LOWER(email) = :email"),
        {"email": email},
    ).fetchone()
    if existing:
        flash("An admin with that email already exists.", "error")
        return redirect(url_for("list_admins"))

    new_id = db.execute(
        text(
            """
            INSERT INTO admins (email, name, password_hash, is_active)
            VALUES (:email, :name, :password_hash, 1)
            RETURNING id
            """
        ),
        {
            "email": email,
            "name": name,
            "password_hash": generate_password_hash(password),
        },
    ).scalar_one()
    record_audit("admin.create", "admin", new_id, f"Created admin {email}")
    db.commit()
    flash(f"Added admin '{name}' ({email}).", "success")
    return redirect(url_for("list_admins"))


@app.route("/admins/<int:admin_id>/toggle", methods=["POST"])
@login_required
def toggle_admin(admin_id):
    """Activate or deactivate another admin account."""
    if str(admin_id) == str(current_user.id):
        flash("You cannot deactivate your own admin account.", "error")
        return redirect(url_for("list_admins"))

    db = get_db()
    row = db.execute(
        text("SELECT id, email, is_active FROM admins WHERE id = :id"),
        {"id": admin_id},
    ).mappings().fetchone()
    if row is None:
        abort(404)

    new_state = 0 if row["is_active"] else 1
    db.execute(
        text("UPDATE admins SET is_active = :state WHERE id = :id"),
        {"state": new_state, "id": admin_id},
    )
    state_label = "activated" if new_state else "deactivated"
    record_audit("admin.toggle_active", "admin", admin_id, f"{state_label} {row['email']}")
    db.commit()
    flash(f"Admin '{row['email']}' has been {state_label}.", "info")
    return redirect(url_for("list_admins"))


@app.route("/admins/<int:admin_id>/reset-password", methods=["POST"])
@login_required
def reset_admin_password(admin_id):
    """Reset an admin account's password."""
    new_password = request.form.get("password", "")
    if len(new_password) < MIN_PRODUCTION_PASSWORD_LENGTH:
        flash(
            f"New password must be at least {MIN_PRODUCTION_PASSWORD_LENGTH} characters.",
            "error",
        )
        return redirect(url_for("list_admins"))

    db = get_db()
    row = db.execute(
        text("SELECT id, email FROM admins WHERE id = :id"),
        {"id": admin_id},
    ).mappings().fetchone()
    if row is None:
        abort(404)

    db.execute(
        text("UPDATE admins SET password_hash = :pw WHERE id = :id"),
        {"pw": generate_password_hash(new_password), "id": admin_id},
    )
    record_audit("admin.reset_password", "admin", admin_id, f"Reset password for {row['email']}")
    db.commit()
    flash(f"Updated password for '{row['email']}'.", "success")
    return redirect(url_for("list_admins"))


@app.route("/audit-log")
@login_required
def audit_log():
    """Display the most recent 100 admin activity entries."""
    db = get_db()
    logs = db.execute(
        text(
            """
            SELECT id, admin_email, action, target_type, target_id, details, created_at
            FROM audit_logs
            ORDER BY id DESC
            LIMIT 100
            """
        )
    ).mappings().fetchall()
    return render_template("audit_log.html", logs=logs)


@app.route("/dashboard")
@login_required
def dashboard():
    """Display upcoming meetings (excluding cancelled ones) and a collapsed cancelled list."""
    db = get_db()

    # Upcoming meetings exclude cancelled records.
    meetings = db.execute(
        text(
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
                meeting_link,
                status
            FROM meetings
            WHERE status != 'cancelled'
            ORDER BY meeting_date ASC, meeting_time ASC, id ASC
            """
        )
    ).mappings().fetchall()

    # Keep cancelled meetings accessible separately (no permanent deletion).
    cancelled_meetings = db.execute(
        text(
            """
            SELECT
                id,
                meeting_type,
                title,
                meeting_date,
                meeting_time,
                duration,
                platform,
                status
            FROM meetings
            WHERE status = 'cancelled'
            ORDER BY meeting_date DESC, meeting_time DESC, id DESC
            """
        )
    ).mappings().fetchall()

    # Fetch linked participant names in one query and group them by meeting ID.
    participant_rows = db.execute(
        text(
            """
            SELECT mp.meeting_id, p.name
            FROM meeting_participants mp
            JOIN participants p ON p.id = mp.participant_id
            ORDER BY LOWER(p.name) ASC
            """
        )
    ).mappings().fetchall()

    participants_by_meeting = {}
    for row in participant_rows:
        participants_by_meeting.setdefault(row["meeting_id"], []).append(row["name"])

    # Count all saved participants for the dashboard summary card.
    total_participants = db.execute(
        text("SELECT COUNT(*) FROM participants")
    ).scalar_one()

    return render_template(
        "dashboard.html",
        meetings=meetings,
        cancelled_meetings=cancelled_meetings,
        participants_by_meeting=participants_by_meeting,
        total_participants=total_participants,
    )


# ---------------------------------------------------------------------------
# 5. Meeting Creation Helpers & Routes
# ---------------------------------------------------------------------------

def build_jitsi_link(meeting_id):
    """Auto-generate a unique Jitsi Meet link for a meeting using its ID."""
    return f"https://meet.jit.si/MeetingPanel-{meeting_id}-{secrets.token_hex(4)}"


def strip_header_newlines(value):
    """Collapse CR/LF characters into single spaces so values are safe for headers and single-line fields."""
    return re.sub(r"[\r\n]+", " ", value or "").strip()


def validate_https_url(url):
    """Return True if url is a well-formed https:// URL with no whitespace or control characters."""
    if not url or len(url) > MAX_LINK_LENGTH:
        return False
    if any(ch.isspace() for ch in url):
        return False
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(parsed.netloc)


def parse_meeting_form(form):
    """Extract and validate fields submitted from the Create Meeting form."""
    meeting_type = strip_header_newlines(form.get("meeting_type", ""))
    title = strip_header_newlines(form.get("title", ""))
    meeting_date = form.get("meeting_date", "").strip()
    meeting_time = form.get("meeting_time", "").strip()
    raw_duration = form.get("duration", "").strip()
    agenda = form.get("agenda", "").strip()
    platform = strip_header_newlines(form.get("platform", "")) or DEFAULT_PLATFORM
    # Manual meeting link applies to Google Meet; Jitsi links are auto-generated on save.
    meeting_link = (
        ""
        if platform == JITSI_PLATFORM
        else strip_header_newlines(form.get("meeting_link", ""))
    )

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
        "platform": platform if platform in MEETING_PLATFORMS else DEFAULT_PLATFORM,
        "meeting_link": meeting_link,
        "participant_ids": selected_participant_ids,
    }

    if meeting_type not in MEETING_TYPES:
        return data, "Please select a valid meeting type."
    if not title:
        return data, "Meeting title is required."
    if len(title) > MAX_TITLE_LENGTH:
        return data, f"Meeting title must be at most {MAX_TITLE_LENGTH} characters."
    if not meeting_date:
        return data, "Meeting date is required."
    try:
        datetime.strptime(meeting_date, "%Y-%m-%d")
    except ValueError:
        return data, "Please enter a valid meeting date (YYYY-MM-DD)."
    if not meeting_time:
        return data, "Meeting time is required."
    try:
        datetime.strptime(meeting_time, "%H:%M")
    except ValueError:
        return data, "Please enter a valid meeting time (HH:MM)."
    if duration not in MEETING_DURATIONS:
        return data, "Please select a valid meeting duration."
    if platform not in MEETING_PLATFORMS:
        return data, "Please select a valid meeting platform."
    if meeting_link and not validate_https_url(meeting_link):
        return data, "Meeting link must be a valid https:// URL."
    if len(agenda) > MAX_AGENDA_LENGTH:
        return data, f"Agenda must be at most {MAX_AGENDA_LENGTH} characters."

    return data, None


def get_all_participants():
    """Return all participants ordered alphabetically for checkbox selection."""
    db = get_db()
    return db.execute(
        text(
            """
            SELECT id, name, whatsapp_number, email, telegram_chat_id
            FROM participants
            ORDER BY LOWER(name) ASC, id ASC
            """
        )
    ).mappings().fetchall()


def get_meeting_participant_ids(meeting_id):
    """Return the list of participant IDs currently assigned to a meeting."""
    db = get_db()
    rows = db.execute(
        text("SELECT participant_id FROM meeting_participants WHERE meeting_id = :meeting_id"),
        {"meeting_id": meeting_id},
    ).mappings().fetchall()
    return [row["participant_id"] for row in rows]


def sync_meeting_participants(meeting_id, selected_ids, valid_participant_ids):
    """Sync participant links while preserving email delivery status for unchanged attendees."""
    db = get_db()
    valid_selected = [pid for pid in selected_ids if pid in valid_participant_ids]

    if valid_selected:
        params = {"meeting_id": meeting_id}
        param_names = []
        for idx, pid in enumerate(valid_selected):
            key = f"pid_{idx}"
            params[key] = pid
            param_names.append(f":{key}")
        placeholders = ",".join(param_names)
        db.execute(
            text(
                f"DELETE FROM meeting_participants WHERE meeting_id = :meeting_id AND participant_id NOT IN ({placeholders})"  # nosec B608
            ),
            params,
        )
    else:
        db.execute(
            text("DELETE FROM meeting_participants WHERE meeting_id = :meeting_id"),
            {"meeting_id": meeting_id},
        )

    for participant_id in valid_selected:
        db.execute(
            text(
                """
                INSERT INTO meeting_participants (meeting_id, participant_id)
                VALUES (:meeting_id, :participant_id)
                ON CONFLICT (meeting_id, participant_id) DO NOTHING
                """
            ),
            {"meeting_id": meeting_id, "participant_id": participant_id},
        )


@app.route("/meetings/create", methods=["GET", "POST"])
@login_required
def create_meeting():
    """Render the Create Meeting form and save a new meeting with selected participants."""
    db = get_db()
    participants = get_all_participants()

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
            meeting_id = db.execute(
                text(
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
                    VALUES (
                        :meeting_type,
                        :title,
                        :meeting_date,
                        :meeting_time,
                        :duration,
                        :agenda,
                        :platform,
                        :meeting_link
                    )
                    RETURNING id
                    """
                ),
                {
                    "meeting_type": meeting["meeting_type"],
                    "title": meeting["title"],
                    "meeting_date": meeting["meeting_date"],
                    "meeting_time": meeting["meeting_time"],
                    "duration": meeting["duration"],
                    "agenda": meeting["agenda"],
                    "platform": meeting["platform"],
                    "meeting_link": meeting["meeting_link"],
                },
            ).scalar_one()

            # Auto-generate the Jitsi Meet link once the meeting ID is assigned.
            if meeting["platform"] == JITSI_PLATFORM:
                jitsi_link = build_jitsi_link(meeting_id)
                db.execute(
                    text("UPDATE meetings SET meeting_link = :link WHERE id = :id"),
                    {"link": jitsi_link, "id": meeting_id},
                )

            valid_participant_ids = {p["id"] for p in participants}
            sync_meeting_participants(
                meeting_id, meeting["participant_ids"], valid_participant_ids
            )
            record_audit("meeting.create", "meeting", meeting_id, f"Created '{meeting['title']}'")
            db.commit()
            flash(f"Created meeting '{meeting['title']}'.", "success")
            return redirect(url_for("dashboard"))

    return render_template(
        "meeting_form.html",
        mode="create",
        meeting=meeting,
        participants=participants,
        meeting_types=MEETING_TYPES,
        meeting_durations=MEETING_DURATIONS,
        meeting_platforms=MEETING_PLATFORMS,
    )


@app.route("/meetings/<int:meeting_id>/edit", methods=["GET", "POST"])
@login_required
def edit_meeting(meeting_id):
    """Reuse the meeting form pre-filled with current values to update a meeting."""
    existing = get_meeting_or_404(meeting_id)
    participants = get_all_participants()

    # Start with the current stored values and currently checked participants.
    meeting = dict(existing)
    meeting["participant_ids"] = get_meeting_participant_ids(meeting_id)

    if request.method == "POST":
        meeting, error = parse_meeting_form(request.form)
        meeting["id"] = meeting_id
        if error:
            flash(error, "error")
        else:
            # Keep an existing Jitsi link when editing, or auto-generate one if newly switched to Jitsi.
            if meeting["platform"] == JITSI_PLATFORM:
                existing_link = existing["meeting_link"] or ""
                if existing_link.startswith(f"https://meet.jit.si/MeetingPanel-{meeting_id}-"):
                    meeting["meeting_link"] = existing_link
                else:
                    meeting["meeting_link"] = build_jitsi_link(meeting_id)

            db = get_db()
            db.execute(
                text(
                    """
                    UPDATE meetings
                    SET meeting_type = :meeting_type,
                        title = :title,
                        meeting_date = :meeting_date,
                        meeting_time = :meeting_time,
                        duration = :duration,
                        agenda = :agenda,
                        platform = :platform,
                        meeting_link = :meeting_link
                    WHERE id = :id
                    """
                ),
                {
                    "meeting_type": meeting["meeting_type"],
                    "title": meeting["title"],
                    "meeting_date": meeting["meeting_date"],
                    "meeting_time": meeting["meeting_time"],
                    "duration": meeting["duration"],
                    "agenda": meeting["agenda"],
                    "platform": meeting["platform"],
                    "meeting_link": meeting["meeting_link"],
                    "id": meeting_id,
                },
            )

            valid_participant_ids = {p["id"] for p in participants}
            sync_meeting_participants(
                meeting_id, meeting["participant_ids"], valid_participant_ids
            )
            record_audit("meeting.edit", "meeting", meeting_id, f"Updated '{meeting['title']}'")
            db.commit()
            flash(f"Updated meeting '{meeting['title']}'.", "success")
            return redirect(url_for("meeting_detail", meeting_id=meeting_id))

    return render_template(
        "meeting_form.html",
        mode="edit",
        meeting=meeting,
        participants=participants,
        meeting_types=MEETING_TYPES,
        meeting_durations=MEETING_DURATIONS,
        meeting_platforms=MEETING_PLATFORMS,
    )


@app.route("/meetings/<int:meeting_id>/duplicate", methods=["GET", "POST"])
@login_required
def duplicate_meeting(meeting_id):
    """Copy an existing meeting into the form with a blank date so Admin picks a new date."""
    original = get_meeting_or_404(meeting_id)
    participants = get_all_participants()

    # Copy all fields and selected participants, leaving meeting_date blank to pick a new date.
    meeting = dict(original)
    meeting["meeting_date"] = ""
    if meeting["platform"] == JITSI_PLATFORM:
        meeting["meeting_link"] = ""
    meeting["participant_ids"] = get_meeting_participant_ids(meeting_id)

    if request.method == "POST":
        meeting, error = parse_meeting_form(request.form)
        meeting["id"] = meeting_id
        if error:
            flash(error, "error")
        else:
            db = get_db()
            # New duplicated meetings are always saved with status='scheduled'.
            new_meeting_id = db.execute(
                text(
                    """
                    INSERT INTO meetings (
                        meeting_type,
                        title,
                        meeting_date,
                        meeting_time,
                        duration,
                        agenda,
                        platform,
                        meeting_link,
                        status
                    )
                    VALUES (
                        :meeting_type,
                        :title,
                        :meeting_date,
                        :meeting_time,
                        :duration,
                        :agenda,
                        :platform,
                        :meeting_link,
                        'scheduled'
                    )
                    RETURNING id
                    """
                ),
                {
                    "meeting_type": meeting["meeting_type"],
                    "title": meeting["title"],
                    "meeting_date": meeting["meeting_date"],
                    "meeting_time": meeting["meeting_time"],
                    "duration": meeting["duration"],
                    "agenda": meeting["agenda"],
                    "platform": meeting["platform"],
                    "meeting_link": meeting["meeting_link"],
                },
            ).scalar_one()

            # Auto-generate a fresh Jitsi Meet link for the duplicated meeting.
            if meeting["platform"] == JITSI_PLATFORM:
                jitsi_link = build_jitsi_link(new_meeting_id)
                db.execute(
                    text("UPDATE meetings SET meeting_link = :link WHERE id = :id"),
                    {"link": jitsi_link, "id": new_meeting_id},
                )

            valid_participant_ids = {p["id"] for p in participants}
            sync_meeting_participants(
                new_meeting_id, meeting["participant_ids"], valid_participant_ids
            )
            record_audit(
                "meeting.duplicate",
                "meeting",
                new_meeting_id,
                f"Duplicated from #{meeting_id} as '{meeting['title']}'",
            )
            db.commit()
            flash(f"Duplicated meeting '{meeting['title']}'.", "success")
            return redirect(url_for("meeting_detail", meeting_id=new_meeting_id))

    return render_template(
        "meeting_form.html",
        mode="duplicate",
        meeting=meeting,
        participants=participants,
        meeting_types=MEETING_TYPES,
        meeting_durations=MEETING_DURATIONS,
        meeting_platforms=MEETING_PLATFORMS,
    )


@app.route("/meetings/<int:meeting_id>/cancel", methods=["POST"])
@login_required
def cancel_meeting(meeting_id):
    """Mark a meeting as cancelled without deleting it permanently."""
    meeting = get_meeting_or_404(meeting_id)
    db = get_db()
    db.execute(
        text("UPDATE meetings SET status = 'cancelled' WHERE id = :id"),
        {"id": meeting_id},
    )
    record_audit("meeting.cancel", "meeting", meeting_id, f"Cancelled '{meeting['title']}'")
    db.commit()
    flash(f"Meeting '{meeting['title']}' has been cancelled.", "info")
    return redirect(url_for("meeting_detail", meeting_id=meeting_id))


def get_meeting_or_404(meeting_id):
    """Fetch a single meeting by ID or return a 404 Not Found error."""
    db = get_db()
    meeting = db.execute(
        text(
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
                meeting_link,
                status
            FROM meetings
            WHERE id = :id
            """
        ),
        {"id": meeting_id},
    ).mappings().fetchone()
    if meeting is None:
        abort(404)
    return meeting


def format_meeting_datetime(meeting_date, meeting_time):
    """Format YYYY-MM-DD and HH:MM into readable English date and time strings."""
    try:
        dt = datetime.strptime(f"{meeting_date} {meeting_time}", "%Y-%m-%d %H:%M")
        formatted_date = dt.strftime("%A, %B %d, %Y").replace(" 0", " ")
        formatted_time = dt.strftime("%I:%M %p").lstrip("0")
        return formatted_date, formatted_time
    except ValueError:
        # Fallback to raw stored strings if format is unexpected.
        return meeting_date, meeting_time


def build_announcement_post(meeting):
    """Generate a ready-to-share English announcement post from meeting details."""
    formatted_date, formatted_time = format_meeting_datetime(
        meeting["meeting_date"], meeting["meeting_time"]
    )

    lines = [
        f"You are invited to our upcoming {meeting['meeting_type']}: {meeting['title']}",
        "",
        f"Date: {formatted_date}",
        f"Time: {formatted_time}",
        f"Duration: {meeting['duration']} minutes",
        f"Platform: {meeting['platform']}",
    ]

    if meeting["meeting_link"]:
        lines.append(f"Meeting Link: {meeting['meeting_link']}")

    if meeting["agenda"]:
        lines.extend(["", "Agenda:", meeting["agenda"]])

    lines.extend(["", "We look forward to seeing you there!"])
    return "\n".join(lines)


def build_whatsapp_link(whatsapp_number, message_text):
    """Build a wa.me link with digits-only phone number and URL-encoded message text."""
    # wa.me expects international digits only (no '+', spaces, or dashes).
    clean_digits = re.sub(r"\D", "", whatsapp_number or "")
    if not clean_digits:
        return None
    return f"https://wa.me/{clean_digits}?text={quote(message_text, safe='')}"


def build_mailto_link(email, subject, body):
    """Build a mailto: link with pre-filled subject and body (does not send automatically)."""
    clean_email = (email or "").strip()
    if not clean_email:
        return None
    encoded_email = quote(clean_email, safe="@.+_-")
    encoded_subject = quote(subject, safe="")
    encoded_body = quote(body, safe="")
    return f"mailto:{encoded_email}?subject={encoded_subject}&body={encoded_body}"


def escape_ics_text(value):
    """Escape special characters required by the RFC 5545 iCalendar specification."""
    text = (value or "").replace("\\", "\\\\")
    text = text.replace(";", "\\;").replace(",", "\\,")
    text = text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
    return text


def build_ics_content(meeting, announcement_post):
    """Generate a standard .ics calendar file string for a meeting."""
    try:
        start_dt = datetime.strptime(
            f"{meeting['meeting_date']} {meeting['meeting_time']}", "%Y-%m-%d %H:%M"
        )
    except ValueError:
        start_dt = datetime.now()

    end_dt = start_dt + timedelta(minutes=int(meeting["duration"]))
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    summary = f"{meeting['meeting_type']}: {meeting['title']}"
    location = meeting["meeting_link"] or meeting["platform"]

    ics_lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Meeting Panel//Admin Scheduler//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:meeting-{meeting['id']}@meeting-panel.local",
        f"DTSTAMP:{dtstamp}",
        # Floating local time keeps the scheduled clock time intact across calendar apps.
        f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}",
        f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}",
        f"SUMMARY:{escape_ics_text(summary)}",
        f"DESCRIPTION:{escape_ics_text(announcement_post)}",
        f"LOCATION:{escape_ics_text(location)}",
    ]

    if meeting["meeting_link"]:
        ics_lines.append(f"URL:{meeting['meeting_link']}")

    # Reminder 1 day before the meeting.
    ics_lines.extend(
        [
            "BEGIN:VALARM",
            "TRIGGER:-P1D",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{escape_ics_text(f'Reminder: {summary} starts in 1 day')}",
            "END:VALARM",
        ]
    )

    # Reminder 30 minutes before the meeting.
    ics_lines.extend(
        [
            "BEGIN:VALARM",
            "TRIGGER:-PT30M",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{escape_ics_text(f'Reminder: {summary} starts in 30 minutes')}",
            "END:VALARM",
        ]
    )

    ics_lines.extend(["END:VEVENT", "END:VCALENDAR", ""])
    return "\r\n".join(ics_lines)


def load_poster_font(size, bold=False):
    """Load a clean TrueType font for Pillow posters, falling back gracefully if unavailable."""
    font_candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
        ]
    )

    for font_path in font_candidates:
        if os.path.isfile(font_path):
            try:
                return ImageFont.truetype(font_path, size)
            except OSError:
                continue

    # Pillow 10.1+ supports sizing the built-in default font.
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def wrap_text_to_width(draw, text, font, max_width, max_lines=3):
    """Wrap text into lines that fit within max_width pixels (breaking long URLs if needed)."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return []

    # Split into words, breaking any single token (such as a long URL) that exceeds max_width.
    tokens = []
    for word in cleaned.split(" "):
        if draw.textlength(word, font=font) <= max_width:
            tokens.append(word)
        else:
            chunk = ""
            for ch in word:
                if chunk and draw.textlength(chunk + ch, font=font) > max_width:
                    tokens.append(chunk)
                    chunk = ch
                else:
                    chunk += ch
            if chunk:
                tokens.append(chunk)

    lines = []
    current_line = ""
    for token in tokens:
        candidate = f"{current_line} {token}".strip() if current_line else token
        if draw.textlength(candidate, font=font) <= max_width:
            current_line = candidate
        else:
            if current_line:
                lines.append(current_line)
            current_line = token

    if current_line:
        lines.append(current_line)

    # Trim to max_lines and add an ellipsis if anything was cut off.
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last_line = lines[-1]
        while last_line and draw.textlength(last_line + "...", font=font) > max_width:
            last_line = last_line[:-1].rstrip()
        lines[-1] = (last_line + "...") if last_line else "..."

    return lines


def build_poster_filename(meeting):
    """Create a safe PNG filename slug for a meeting poster."""
    slug = re.sub(r"[^a-z0-9]+", "-", meeting["title"].lower()).strip("-")
    return f"meeting-{meeting['id']}-{slug or 'event'}-poster.png"


def build_poster_png(meeting):
    """Generate a clean 1080x1080 PNG poster for a meeting using Pillow."""
    if Image is None or ImageDraw is None or ImageFont is None:
        raise RuntimeError("Pillow is not installed. Run 'pip install -r requirements.txt'.")

    # Color themes matched to each meeting type badge in the web UI.
    type_themes = {
        "Session": {
            "accent": "#7c3aed",
            "badge_bg": "#f3e8ff",
            "badge_text": "#6b21a8",
            "badge_border": "#ddd6fe",
        },
        "Webinar": {
            "accent": "#0d9488",
            "badge_bg": "#ccfbf1",
            "badge_text": "#115e59",
            "badge_border": "#99f6e4",
        },
        "Training Class": {
            "accent": "#d97706",
            "badge_bg": "#fef3c7",
            "badge_text": "#92400e",
            "badge_border": "#fde68a",
        },
        "Meeting": {
            "accent": "#2563eb",
            "badge_bg": "#dbeafe",
            "badge_text": "#1d4ed8",
            "badge_border": "#bfdbfe",
        },
    }
    theme = type_themes.get(meeting["meeting_type"], type_themes["Meeting"])

    formatted_date, formatted_time = format_meeting_datetime(
        meeting["meeting_date"], meeting["meeting_time"]
    )

    width, height = 1080, 1080
    image = Image.new("RGB", (width, height), "#f1f5f9")
    draw = ImageDraw.Draw(image)

    # Top accent stripe across the canvas for visual polish.
    draw.rectangle([(0, 0), (width, 18)], fill=theme["accent"])

    # Clean white centered card with subtle border.
    card_left, card_top, card_right, card_bottom = 64, 64, 1016, 1016
    draw.rounded_rectangle(
        [(card_left, card_top), (card_right, card_bottom)],
        radius=28,
        fill="#ffffff",
        outline="#cbd5e1",
        width=2,
    )

    content_left = 128
    content_right = 952
    content_width = content_right - content_left

    # 1. Meeting Type pill badge (and Cancelled badge if applicable).
    badge_font = load_poster_font(24, bold=True)
    badge_text = (meeting["meeting_type"] or "Meeting").upper()
    badge_text_w = draw.textlength(badge_text, font=badge_font)
    badge_box = [content_left, 118, content_left + badge_text_w + 52, 168]
    draw.rounded_rectangle(
        badge_box,
        radius=25,
        fill=theme["badge_bg"],
        outline=theme["badge_border"],
        width=2,
    )
    draw.text(
        (content_left + 26, 130),
        badge_text,
        fill=theme["badge_text"],
        font=badge_font,
    )

    if meeting["status"] == "cancelled":
        cancel_text = "CANCELLED"
        cancel_x = badge_box[2] + 16
        cancel_w = draw.textlength(cancel_text, font=badge_font)
        draw.rounded_rectangle(
            [cancel_x, 118, cancel_x + cancel_w + 48, 168],
            radius=25,
            fill="#fee2e2",
            outline="#fecaca",
            width=2,
        )
        draw.text((cancel_x + 24, 130), cancel_text, fill="#b91c1c", font=badge_font)

    # 2. Meeting Title (auto-sizes slightly down for very long titles).
    title_font_size = 54
    title_font = load_poster_font(title_font_size, bold=True)
    title_lines = wrap_text_to_width(
        draw, meeting["title"], title_font, content_width, max_lines=4
    )
    if len(title_lines) > 3:
        title_font_size = 44
        title_font = load_poster_font(title_font_size, bold=True)
        title_lines = wrap_text_to_width(
            draw, meeting["title"], title_font, content_width, max_lines=3
        )

    y = 204
    title_line_height = int(title_font_size * 1.28)
    for line in title_lines:
        draw.text((content_left, y), line, fill="#0f172a", font=title_font)
        y += title_line_height

    # Subtle divider separating title and schedule details.
    y += 22
    draw.line([(content_left, y), (content_right, y)], fill="#e2e8f0", width=2)
    y += 34

    label_font = load_poster_font(20, bold=True)
    value_font = load_poster_font(34, bold=True)

    # 3. Date (includes weekday from format_meeting_datetime).
    draw.text((content_left, y), "DATE", fill="#64748b", font=label_font)
    date_lines = wrap_text_to_width(
        draw, formatted_date, value_font, content_width, max_lines=2
    )
    y += 30
    for line in date_lines:
        draw.text((content_left, y), line, fill="#0f172a", font=value_font)
        y += 44
    y += 24

    # 4. Time & Duration side by side.
    right_col_x = content_left + 428
    draw.text((content_left, y), "TIME", fill="#64748b", font=label_font)
    draw.text((right_col_x, y), "DURATION", fill="#64748b", font=label_font)
    y += 30
    draw.text((content_left, y), formatted_time, fill="#0f172a", font=value_font)
    draw.text(
        (right_col_x, y),
        f"{meeting['duration']} minutes",
        fill="#0f172a",
        font=value_font,
    )
    y += 72

    # 5. Platform.
    draw.text((content_left, y), "PLATFORM", fill="#64748b", font=label_font)
    y += 30
    draw.text(
        (content_left, y),
        meeting["platform"] or DEFAULT_PLATFORM,
        fill="#0f172a",
        font=value_font,
    )
    y += 76

    # 6. Join Link card near the bottom of the poster.
    link_text = (meeting["meeting_link"] or "").strip()
    link_display = link_text if link_text else "Join link will be shared separately"
    link_color = "#1d4ed8" if link_text else "#64748b"
    link_font = load_poster_font(25, bold=bool(link_text))
    link_lines = wrap_text_to_width(
        draw, link_display, link_font, content_width - 56, max_lines=3
    )

    box_height = 76 + len(link_lines) * 34
    box_top = min(max(y, 720), card_bottom - box_height - 70)
    box_bottom = box_top + box_height

    draw.rounded_rectangle(
        [(content_left, box_top), (content_right, box_bottom)],
        radius=16,
        fill="#f8fafc",
        outline="#cbd5e1",
        width=2,
    )
    # Small left accent indicator inside the Join Link box.
    draw.rounded_rectangle(
        [(content_left, box_top), (content_left + 8, box_bottom)],
        radius=4,
        fill=theme["accent"],
    )
    draw.text((content_left + 28, box_top + 20), "JOIN LINK", fill="#64748b", font=label_font)

    link_y = box_top + 52
    for line in link_lines:
        draw.text((content_left + 28, link_y), line, fill=link_color, font=link_font)
        link_y += 34

    # Clean footer at the bottom of the card.
    footer_font = load_poster_font(20, bold=False)
    footer_text = "Meeting Panel"
    footer_w = draw.textlength(footer_text, font=footer_font)
    draw.text(
        ((width - footer_w) / 2, card_bottom - 48),
        footer_text,
        fill="#94a3b8",
        font=footer_font,
    )

    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def truncate_telegram_caption(text, limit=TELEGRAM_CAPTION_LIMIT):
    """Keep Telegram sendPhoto captions within the 1024-character Bot API limit."""
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def parse_telegram_api_error(raw_body, fallback_message):
    """Extract Telegram's human-readable error description from a JSON response body."""
    try:
        payload = json.loads(raw_body)
        if isinstance(payload, dict) and payload.get("description"):
            return str(payload["description"])
    except (ValueError, TypeError):
        pass
    return fallback_message


def build_multipart_form_data(fields, files):
    """Build a multipart/form-data request body for Telegram sendPhoto uploads."""
    boundary = f"----MeetingPanelBoundary{uuid.uuid4().hex}"
    body = bytearray()

    # Add regular text fields (such as chat_id and caption).
    for name, value in fields.items():
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8")
        )
        body.extend(str(value).encode("utf-8"))
        body.extend(b"\r\n")

    # Add binary file fields (such as the PNG poster).
    for name, (filename, content_type, file_bytes) in files.items():
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode(
                "utf-8"
            )
        )
        body.extend(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        body.extend(file_bytes)
        body.extend(b"\r\n")

    body.extend(f"--{boundary}--\r\n".encode("utf-8"))
    return bytes(body), f"multipart/form-data; boundary={boundary}"


def send_telegram_request(
    bot_token,
    method,
    data,
    headers,
    urlopen_fn=None,
):
    """Send a single POST request to the Telegram Bot API and return (ok, error_message)."""
    if urlopen_fn is None:
        urlopen_fn = urllib.request.urlopen
    url = f"{TELEGRAM_API_BASE}/bot{bot_token}/{method}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    context = ssl.create_default_context()

    try:
        with urlopen_fn(req, timeout=15, context=context) as resp:
            raw_body = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw_body)
            if payload.get("ok"):
                return True, ""
            return False, str(payload.get("description") or "Telegram API returned ok=false.")
    except urllib.error.HTTPError as exc:
        raw_body = exc.read().decode("utf-8", errors="replace")
        return False, parse_telegram_api_error(raw_body, f"HTTP {exc.code}: {exc.reason}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, str(exc)


def send_telegram_messages(
    recipients,
    message_text,
    bot_token,
    poster_bytes=None,
    poster_filename="meeting-poster.png",
    urlopen_fn=None,
):
    """Send text (sendMessage) or poster image (sendPhoto) via Telegram Bot API per recipient."""
    results = {}

    for person in recipients:
        chat_id = (person["telegram_chat_id"] or "").strip()
        if not chat_id:
            results[person["id"]] = ("failed", "No Telegram Chat ID saved.")
            continue

        if not bot_token:
            results[person["id"]] = (
                "failed",
                "TELEGRAM_BOT_TOKEN is not configured in .env.",
            )
            continue

        if poster_bytes is not None:
            # Send the 1080x1080 PNG poster with the announcement as the photo caption.
            body, content_type = build_multipart_form_data(
                fields={
                    "chat_id": chat_id,
                    "caption": truncate_telegram_caption(message_text),
                },
                files={
                    "photo": (poster_filename, "image/png", poster_bytes),
                },
            )
            ok, error_message = send_telegram_request(
                bot_token,
                "sendPhoto",
                body,
                {"Content-Type": content_type},
                urlopen_fn=urlopen_fn,
            )
        else:
            # Send the plain-text meeting announcement using Telegram's sendMessage endpoint.
            body = json.dumps({"chat_id": chat_id, "text": message_text}).encode("utf-8")
            ok, error_message = send_telegram_request(
                bot_token,
                "sendMessage",
                body,
                {"Content-Type": "application/json"},
                urlopen_fn=urlopen_fn,
            )

        results[person["id"]] = ("sent", "") if ok else ("failed", error_message)

    return results


def send_meeting_emails(
    meeting,
    recipients,
    announcement_post,
    gmail_user,
    gmail_app_password,
    smtp_cls=None,
    poster_bytes=None,
    poster_filename="meeting-poster.png",
):
    """Send the announcement post (with optional PNG poster attachment) via Gmail SMTP."""
    if smtp_cls is None:
        smtp_cls = smtplib.SMTP_SSL
    subject = strip_header_newlines(f"{meeting['meeting_type']}: {meeting['title']}")
    from_email = strip_header_newlines(gmail_user)
    results = {}
    sendable = []

    # Separate recipients who have an email address from those missing one.
    for person in recipients:
        to_email = strip_header_newlines(person["email"] or "")
        if not to_email:
            results[person["id"]] = ("failed", "No email address saved.")
        else:
            sendable.append((person["id"], to_email))

    if not sendable:
        return results

    # Connect once to Gmail SMTP over SSL and send one message per recipient.
    try:
        context = ssl.create_default_context()
        with smtp_cls(
            GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, context=context, timeout=15
        ) as server:
            server.login(from_email, gmail_app_password)

            for participant_id, to_email in sendable:
                try:
                    msg = EmailMessage()
                    msg["From"] = from_email
                    msg["To"] = to_email
                    msg["Subject"] = subject
                    msg.set_content(announcement_post)

                    # Attach the generated PNG poster when sending in poster mode.
                    if poster_bytes is not None:
                        msg.add_attachment(
                            poster_bytes,
                            maintype="image",
                            subtype="png",
                            filename=poster_filename,
                        )

                    server.send_message(msg)
                    results[participant_id] = ("sent", "")
                except (smtplib.SMTPException, OSError, ValueError) as exc:
                    results[participant_id] = ("failed", str(exc))
    except (smtplib.SMTPException, OSError) as exc:
        # Connection or authentication failed before sending to remaining recipients.
        error_text = f"SMTP connection/login failed: {exc}"
        for participant_id, _ in sendable:
            if participant_id not in results:
                results[participant_id] = ("failed", error_text)

    return results


@app.route("/meetings/<int:meeting_id>")
@login_required
def meeting_detail(meeting_id):
    """Show meeting details, generated English post, ICS/poster buttons, and participant status."""
    meeting = get_meeting_or_404(meeting_id)
    db = get_db()

    # Load participants assigned to this meeting along with recorded Email and Telegram status.
    participant_rows = db.execute(
        text(
            """
            SELECT
                p.id,
                p.name,
                p.whatsapp_number,
                p.email,
                p.telegram_chat_id,
                p.notify_email,
                p.notify_whatsapp,
                p.notify_telegram,
                mp.email_status,
                mp.email_error,
                mp.telegram_status,
                mp.telegram_error
            FROM meeting_participants mp
            JOIN participants p ON p.id = mp.participant_id
            WHERE mp.meeting_id = :meeting_id
            ORDER BY LOWER(p.name) ASC, p.id ASC
            """
        ),
        {"meeting_id": meeting_id},
    ).mappings().fetchall()

    announcement_post = build_announcement_post(meeting)
    formatted_date, formatted_time = format_meeting_datetime(
        meeting["meeting_date"], meeting["meeting_time"]
    )
    email_subject = f"{meeting['meeting_type']}: {meeting['title']}"

    # Attach pre-filled WhatsApp (wa.me), Email (mailto:), and channel delivery status per person.
    participant_cards = []
    email_enabled_count = 0
    telegram_enabled_count = 0
    for row in participant_rows:
        if row["notify_email"]:
            email_enabled_count += 1
        if row["notify_telegram"]:
            telegram_enabled_count += 1
        participant_cards.append(
            {
                "id": row["id"],
                "name": row["name"],
                "whatsapp_number": row["whatsapp_number"],
                "email": row["email"],
                "telegram_chat_id": row["telegram_chat_id"],
                "notify_email": row["notify_email"],
                "notify_whatsapp": row["notify_whatsapp"],
                "notify_telegram": row["notify_telegram"],
                "email_status": row["email_status"],
                "email_error": row["email_error"],
                "telegram_status": row["telegram_status"],
                "telegram_error": row["telegram_error"],
                "whatsapp_link": build_whatsapp_link(
                    row["whatsapp_number"], announcement_post
                ),
                "email_link": build_mailto_link(
                    row["email"], email_subject, announcement_post
                ),
            }
        )

    return render_template(
        "meeting_detail.html",
        meeting=meeting,
        formatted_date=formatted_date,
        formatted_time=formatted_time,
        announcement_post=announcement_post,
        participants=participant_cards,
        email_enabled_count=email_enabled_count,
        telegram_enabled_count=telegram_enabled_count,
    )


def deliver_meeting_notifications(meeting_id, include_poster=False):
    """Send announcement (or poster) to Email-enabled and Telegram-enabled meeting participants."""
    meeting = get_meeting_or_404(meeting_id)
    if meeting["status"] == "cancelled":
        flash("Cannot send notifications for a cancelled meeting.", "error")
        return redirect(url_for("meeting_detail", meeting_id=meeting_id))
    db = get_db()

    email_recipients = db.execute(
        text(
            """
            SELECT p.id, p.name, p.email
            FROM meeting_participants mp
            JOIN participants p ON p.id = mp.participant_id
            WHERE mp.meeting_id = :meeting_id AND p.notify_email = 1
            ORDER BY LOWER(p.name) ASC, p.id ASC
            """
        ),
        {"meeting_id": meeting_id},
    ).mappings().fetchall()

    telegram_recipients = db.execute(
        text(
            """
            SELECT p.id, p.name, p.telegram_chat_id
            FROM meeting_participants mp
            JOIN participants p ON p.id = mp.participant_id
            WHERE mp.meeting_id = :meeting_id AND p.notify_telegram = 1
            ORDER BY LOWER(p.name) ASC, p.id ASC
            """
        ),
        {"meeting_id": meeting_id},
    ).mappings().fetchall()

    if not email_recipients and not telegram_recipients:
        flash(
            "No selected participants have Notify by Email or Notify by Telegram turned on.",
            "info",
        )
        return redirect(url_for("meeting_detail", meeting_id=meeting_id))

    announcement_post = build_announcement_post(meeting)
    poster_bytes = None
    poster_filename = build_poster_filename(meeting)

    # Generate the 1080x1080 PNG poster once when sending in poster mode.
    if include_poster:
        try:
            poster_bytes = build_poster_png(meeting)
        except RuntimeError as exc:
            flash(str(exc), "error")
            return redirect(url_for("meeting_detail", meeting_id=meeting_id))

    total_sent = 0
    total_failed = 0
    channel_summaries = []

    # 1. Send via Gmail SMTP to participants with Notify by Email turned on.
    if email_recipients:
        gmail_user = os.environ.get("GMAIL_USER", "").strip()
        gmail_app_password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()

        if not gmail_user or not gmail_app_password:
            email_results = {
                person["id"]: (
                    "failed",
                    "Gmail SMTP credentials are not configured in .env.",
                )
                for person in email_recipients
            }
        else:
            email_results = send_meeting_emails(
                meeting,
                email_recipients,
                announcement_post,
                gmail_user,
                gmail_app_password,
                poster_bytes=poster_bytes,
                poster_filename=poster_filename,
            )

        email_sent = 0
        email_failed = 0
        for participant_id, (status, error_message) in email_results.items():
            if status == "sent":
                email_sent += 1
            else:
                email_failed += 1
            db.execute(
                text(
                    """
                    UPDATE meeting_participants
                    SET email_status = :status, email_error = :error
                    WHERE meeting_id = :meeting_id AND participant_id = :participant_id
                    """
                ),
                {
                    "status": status,
                    "error": error_message,
                    "meeting_id": meeting_id,
                    "participant_id": participant_id,
                },
            )

        total_sent += email_sent
        total_failed += email_failed
        channel_summaries.append(f"Email: {email_sent} sent, {email_failed} failed")

    # 2. Send via Telegram Bot API to participants with Notify by Telegram turned on.
    if telegram_recipients:
        # Read bot token strictly from environment variables (loaded from .env).
        telegram_bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        telegram_results = send_telegram_messages(
            telegram_recipients,
            announcement_post,
            telegram_bot_token,
            poster_bytes=poster_bytes,
            poster_filename=poster_filename,
        )

        telegram_sent = 0
        telegram_failed = 0
        for participant_id, (status, error_message) in telegram_results.items():
            if status == "sent":
                telegram_sent += 1
            else:
                telegram_failed += 1
            db.execute(
                text(
                    """
                    UPDATE meeting_participants
                    SET telegram_status = :status, telegram_error = :error
                    WHERE meeting_id = :meeting_id AND participant_id = :participant_id
                    """
                ),
                {
                    "status": status,
                    "error": error_message,
                    "meeting_id": meeting_id,
                    "participant_id": participant_id,
                },
            )

        total_sent += telegram_sent
        total_failed += telegram_failed
        channel_summaries.append(
            f"Telegram: {telegram_sent} sent, {telegram_failed} failed"
        )

    action_key = "meeting.send_poster" if include_poster else "meeting.send_all"
    action_label = "Send Poster" if include_poster else "Send to All"
    summary_text = f"{action_label} complete — " + "; ".join(channel_summaries) + "."
    record_audit(action_key, "meeting", meeting_id, summary_text)
    db.commit()

    if total_failed == 0:
        flash(summary_text, "success")
    elif total_sent == 0:
        flash(summary_text, "error")
    else:
        flash(summary_text, "info")

    return redirect(url_for("meeting_detail", meeting_id=meeting_id))


@app.route("/meetings/<int:meeting_id>/send-all", methods=["POST"])
@login_required
def send_meeting_all(meeting_id):
    """Send the meeting announcement by Email and Telegram to enabled participants."""
    return deliver_meeting_notifications(meeting_id, include_poster=False)


@app.route("/meetings/<int:meeting_id>/send-poster", methods=["POST"])
@login_required
def send_meeting_poster(meeting_id):
    """Send the meeting PNG poster via Telegram sendPhoto and Email attachment."""
    return deliver_meeting_notifications(meeting_id, include_poster=True)


@app.route("/meetings/<int:meeting_id>/send-email", methods=["POST"])
@login_required
def send_meeting_email(meeting_id):
    """Send the meeting announcement post via Gmail SMTP to participants with Notify by Email on."""
    meeting = get_meeting_or_404(meeting_id)
    if meeting["status"] == "cancelled":
        flash("Cannot send notifications for a cancelled meeting.", "error")
        return redirect(url_for("meeting_detail", meeting_id=meeting_id))
    db = get_db()

    # Read Gmail credentials strictly from environment variables (loaded from .env).
    gmail_user = os.environ.get("GMAIL_USER", "").strip()
    gmail_app_password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()

    if not gmail_user or not gmail_app_password:
        flash(
            "Gmail SMTP credentials are not configured. Set GMAIL_USER and GMAIL_APP_PASSWORD in your .env file.",
            "error",
        )
        return redirect(url_for("meeting_detail", meeting_id=meeting_id))

    # Select only assigned participants who have Notify by Email enabled.
    recipients = db.execute(
        text(
            """
            SELECT p.id, p.name, p.email
            FROM meeting_participants mp
            JOIN participants p ON p.id = mp.participant_id
            WHERE mp.meeting_id = :meeting_id AND p.notify_email = 1
            ORDER BY LOWER(p.name) ASC, p.id ASC
            """
        ),
        {"meeting_id": meeting_id},
    ).mappings().fetchall()

    if not recipients:
        flash("No selected participants have Notify by Email turned on.", "info")
        return redirect(url_for("meeting_detail", meeting_id=meeting_id))

    announcement_post = build_announcement_post(meeting)
    results = send_meeting_emails(
        meeting, recipients, announcement_post, gmail_user, gmail_app_password
    )

    sent_count = 0
    failed_count = 0

    # Save Sent / Failed status per participant so it displays clearly on the detail page.
    for participant_id, (status, error_message) in results.items():
        if status == "sent":
            sent_count += 1
        else:
            failed_count += 1

        db.execute(
            text(
                """
                UPDATE meeting_participants
                SET email_status = :status, email_error = :error
                WHERE meeting_id = :meeting_id AND participant_id = :participant_id
                """
            ),
            {
                "status": status,
                "error": error_message,
                "meeting_id": meeting_id,
                "participant_id": participant_id,
            },
        )

    record_audit(
        "meeting.send_email",
        "meeting",
        meeting_id,
        f"Email: {sent_count} sent, {failed_count} failed",
    )
    db.commit()

    if failed_count == 0:
        flash(f"Sent email to {sent_count} participant(s).", "success")
    elif sent_count == 0:
        flash(f"Failed to send email to all {failed_count} participant(s).", "error")
    else:
        flash(
            f"Email sending complete: {sent_count} sent, {failed_count} failed.",
            "info",
        )

    return redirect(url_for("meeting_detail", meeting_id=meeting_id))


@app.route("/meetings/<int:meeting_id>/poster")
@login_required
def download_meeting_poster(meeting_id):
    """Generate and return a downloadable 1080x1080 PNG poster for the meeting."""
    meeting = get_meeting_or_404(meeting_id)
    try:
        poster_bytes = build_poster_png(meeting)
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(url_for("meeting_detail", meeting_id=meeting_id))

    filename = build_poster_filename(meeting)
    return Response(
        poster_bytes,
        mimetype="image/png",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.route("/meetings/<int:meeting_id>/ics")
@login_required
def download_meeting_ics(meeting_id):
    """Generate and return a downloadable .ics calendar file for the meeting."""
    meeting = get_meeting_or_404(meeting_id)
    announcement_post = build_announcement_post(meeting)
    ics_content = build_ics_content(meeting, announcement_post)

    # Create a safe filename slug from the meeting title.
    slug = re.sub(r"[^a-z0-9]+", "-", meeting["title"].lower()).strip("-")
    filename = f"meeting-{meeting['id']}-{slug or 'event'}.ics"

    return Response(
        ics_content,
        mimetype="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# 6. Participant Helpers & Routes
# ---------------------------------------------------------------------------

def get_participant_or_404(participant_id):
    """Fetch a single participant by ID or return a 404 Not Found error."""
    db = get_db()
    participant = db.execute(
        text(
            """
            SELECT
                id,
                name,
                whatsapp_number,
                email,
                telegram_chat_id,
                notify_email,
                notify_whatsapp,
                notify_telegram
            FROM participants
            WHERE id = :id
            """
        ),
        {"id": participant_id},
    ).mappings().fetchone()
    if participant is None:
        abort(404)
    return participant


def validate_participant_fields(name, whatsapp_number, email, telegram_chat_id):
    """Validate sanitized participant fields and return an error message or None."""
    if not name:
        return "Participant name is required."
    if len(name) > MAX_NAME_LENGTH:
        return f"Participant name must be at most {MAX_NAME_LENGTH} characters."
    if email:
        if len(email) > MAX_EMAIL_LENGTH or not EMAIL_RE.match(email):
            return "Please enter a valid email address."
    if whatsapp_number:
        digits = re.sub(r"\D", "", whatsapp_number)
        if (
            len(whatsapp_number) > MAX_PHONE_LENGTH
            or not PHONE_ALLOWED_RE.match(whatsapp_number)
            or len(digits) < 7
            or len(digits) > 15
        ):
            return "Please enter a valid WhatsApp phone number (7–15 digits)."
    if telegram_chat_id:
        if (
            len(telegram_chat_id) > MAX_TELEGRAM_ID_LENGTH
            or not TELEGRAM_CHAT_ID_RE.match(telegram_chat_id)
        ):
            return "Please enter a valid Telegram Chat ID (numeric ID or @username)."
    return None


def parse_participant_form(form):
    """Extract and validate participant fields submitted from an HTML form."""
    data = {
        "name": strip_header_newlines(form.get("name", "")),
        "whatsapp_number": strip_header_newlines(form.get("whatsapp_number", "")),
        "email": strip_header_newlines(form.get("email", "")),
        "telegram_chat_id": strip_header_newlines(form.get("telegram_chat_id", "")),
        # Checkboxes are present in form data only when checked.
        "notify_email": 1 if form.get("notify_email") else 0,
        "notify_whatsapp": 1 if form.get("notify_whatsapp") else 0,
        "notify_telegram": 1 if form.get("notify_telegram") else 0,
    }
    error = validate_participant_fields(
        data["name"],
        data["whatsapp_number"],
        data["email"],
        data["telegram_chat_id"],
    )
    return data, error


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
        text(
            """
            SELECT
                id,
                name,
                whatsapp_number,
                email,
                telegram_chat_id,
                notify_email,
                notify_whatsapp,
                notify_telegram
            FROM participants
            ORDER BY LOWER(name) ASC, id ASC
            """
        )
    ).mappings().fetchall()
    return render_template("participants_list.html", participants=participants)


@app.route("/participants/add", methods=["GET", "POST"])
@login_required
def add_participant():
    """Render the add-participant form and save a new participant."""
    # Default values for a new participant form.
    participant = {
        "name": "",
        "whatsapp_number": "",
        "email": "",
        "telegram_chat_id": "",
        "notify_email": 1,
        "notify_whatsapp": 1,
        "notify_telegram": 0,
    }

    if request.method == "POST":
        participant, error = parse_participant_form(request.form)
        if error:
            flash(error, "error")
        else:
            db = get_db()
            new_id = db.execute(
                text(
                    """
                    INSERT INTO participants (
                        name,
                        whatsapp_number,
                        email,
                        telegram_chat_id,
                        notify_email,
                        notify_whatsapp,
                        notify_telegram
                    )
                    VALUES (
                        :name,
                        :whatsapp_number,
                        :email,
                        :telegram_chat_id,
                        :notify_email,
                        :notify_whatsapp,
                        :notify_telegram
                    )
                    RETURNING id
                    """
                ),
                {
                    "name": participant["name"],
                    "whatsapp_number": participant["whatsapp_number"],
                    "email": participant["email"],
                    "telegram_chat_id": participant["telegram_chat_id"],
                    "notify_email": participant["notify_email"],
                    "notify_whatsapp": participant["notify_whatsapp"],
                    "notify_telegram": participant["notify_telegram"],
                },
            ).scalar_one()
            record_audit(
                "participant.create", "participant", new_id, f"Added '{participant['name']}'"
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
                text(
                    """
                    UPDATE participants
                    SET name = :name,
                        whatsapp_number = :whatsapp_number,
                        email = :email,
                        telegram_chat_id = :telegram_chat_id,
                        notify_email = :notify_email,
                        notify_whatsapp = :notify_whatsapp,
                        notify_telegram = :notify_telegram
                    WHERE id = :id
                    """
                ),
                {
                    "name": participant["name"],
                    "whatsapp_number": participant["whatsapp_number"],
                    "email": participant["email"],
                    "telegram_chat_id": participant["telegram_chat_id"],
                    "notify_email": participant["notify_email"],
                    "notify_whatsapp": participant["notify_whatsapp"],
                    "notify_telegram": participant["notify_telegram"],
                    "id": participant_id,
                },
            )
            record_audit(
                "participant.edit",
                "participant",
                participant_id,
                f"Updated '{participant['name']}'",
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
        db.execute(
            text("DELETE FROM participants WHERE id = :id"),
            {"id": participant_id},
        )
        record_audit(
            "participant.delete",
            "participant",
            participant_id,
            f"Deleted '{participant['name']}'",
        )
        db.commit()
        flash(f"Deleted participant '{participant['name']}'.", "info")
        return redirect(url_for("list_participants"))

    return render_template("participant_delete.html", participant=participant)


@app.route("/participants/import", methods=["GET", "POST"])
@login_required
def import_participants():
    """Upload a CSV file and bulk-insert participants."""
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
            name = strip_header_newlines(row.get("name", ""))
            whatsapp_number = strip_header_newlines(
                row.get("whatsapp_number")
                or row.get("whatsapp")
                or row.get("phone")
                or ""
            )
            email = strip_header_newlines(row.get("email", ""))
            telegram_chat_id = strip_header_newlines(
                row.get("telegram_chat_id")
                or row.get("telegram")
                or row.get("chat_id")
                or ""
            )

            if validate_participant_fields(
                name, whatsapp_number, email, telegram_chat_id
            ):
                skipped_count += 1
                continue

            # Read toggle columns if provided; otherwise enable when contact info exists.
            raw_notify_email = row.get("notify_email", row.get("notify_by_email"))
            raw_notify_whatsapp = row.get("notify_whatsapp", row.get("notify_by_whatsapp"))
            raw_notify_telegram = row.get("notify_telegram", row.get("notify_by_telegram"))

            notify_email = parse_csv_bool(raw_notify_email, default=1 if email else 0)
            notify_whatsapp = parse_csv_bool(
                raw_notify_whatsapp, default=1 if whatsapp_number else 0
            )
            notify_telegram = parse_csv_bool(
                raw_notify_telegram, default=1 if telegram_chat_id else 0
            )

            db.execute(
                text(
                    """
                    INSERT INTO participants (
                        name,
                        whatsapp_number,
                        email,
                        telegram_chat_id,
                        notify_email,
                        notify_whatsapp,
                        notify_telegram
                    )
                    VALUES (
                        :name,
                        :whatsapp_number,
                        :email,
                        :telegram_chat_id,
                        :notify_email,
                        :notify_whatsapp,
                        :notify_telegram
                    )
                    """
                ),
                {
                    "name": name,
                    "whatsapp_number": whatsapp_number,
                    "email": email,
                    "telegram_chat_id": telegram_chat_id,
                    "notify_email": notify_email,
                    "notify_whatsapp": notify_whatsapp,
                    "notify_telegram": notify_telegram,
                },
            )
            imported_count += 1

        record_audit(
            "participant.import",
            "participant",
            None,
            f"Imported {imported_count}, skipped {skipped_count}",
        )
        db.commit()

        if skipped_count:
            flash(
                f"Imported {imported_count} participant(s). Skipped {skipped_count} invalid row(s).",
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
    # Read the port from the PORT environment variable (Render sets this; default to 5000 locally).
    port = int(os.environ.get("PORT") or 5000)

    # Keep debug mode off in production; enable it locally only with FLASK_DEBUG=true.
    debug = (
        not is_production_env()
        and os.environ.get("FLASK_DEBUG", "false").lower() in ("1", "true", "yes")
    )

    # Bind to 0.0.0.0 in production/containers (e.g., Render), and 127.0.0.1 locally.
    default_host = "0.0.0.0" if is_production_env() else "127.0.0.1"  # nosec B104
    host = os.environ.get("HOST", default_host)
    app.run(host=host, port=port, debug=debug)
