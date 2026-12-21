import atexit
import os
import tempfile

import pytest

# Point DATABASE_PATH to a temporary file before importing app so tests never touch meetings.db.
_import_tmpdir = tempfile.TemporaryDirectory(prefix="meeting-panel-tests-")
atexit.register(_import_tmpdir.cleanup)
os.environ["DATABASE_PATH"] = os.path.join(_import_tmpdir.name, "import.db")
os.environ.pop("DATABASE_URL", None)

import app as meeting_app  # noqa: E402


@pytest.fixture
def app_instance(tmp_path, monkeypatch):
    """Configure the Flask app with an isolated SQLite DB and clean state for each test."""
    db_path = tmp_path / "test_meetings.db"
    monkeypatch.setitem(meeting_app.app.config, "TESTING", True)
    monkeypatch.setitem(meeting_app.app.config, "DATABASE_URL", "")
    monkeypatch.setitem(meeting_app.app.config, "DATABASE", str(db_path))
    monkeypatch.setitem(meeting_app.app.config, "SECRET_KEY", "test-secret-key-at-least-16")
    monkeypatch.setitem(meeting_app.app.config, "ADMIN_EMAIL", "admin@test.local")
    monkeypatch.setitem(meeting_app.app.config, "ADMIN_PASSWORD", "test-admin-password")
    monkeypatch.setitem(meeting_app.app.config, "ADMIN_PASSWORD_HASH", "")
    monkeypatch.setitem(meeting_app.app.config, "WTF_CSRF_ENABLED", False)

    # Reset in-memory rate-limit counters between tests.
    meeting_app.limiter.reset()

    with meeting_app.app.app_context():
        meeting_app.init_db()

    return meeting_app.app


@pytest.fixture
def client(app_instance):
    """Return an unauthenticated Flask test client."""
    return app_instance.test_client()


@pytest.fixture
def auth_client(app_instance):
    """Return a logged-in admin Flask test client (via Flask-Login)."""
    client = app_instance.test_client()
    resp = client.post(
        "/login",
        data={"email": "admin@test.local", "password": "test-admin-password"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    meeting_app.limiter.reset()
    return client
