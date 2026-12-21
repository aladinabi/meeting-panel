import atexit
import os
import tempfile

import pytest

# Point DATABASE_PATH to a temporary file before importing app so tests never touch meetings.db.
_import_tmpdir = tempfile.TemporaryDirectory(prefix="meeting-panel-tests-")
atexit.register(_import_tmpdir.cleanup)
os.environ["DATABASE_PATH"] = os.path.join(_import_tmpdir.name, "import.db")

import app as meeting_app  # noqa: E402


@pytest.fixture
def app_instance(tmp_path, monkeypatch):
    """Configure the Flask app with an isolated SQLite DB and clean env for each test."""
    db_path = tmp_path / "test_meetings.db"
    monkeypatch.setitem(meeting_app.app.config, "TESTING", True)
    monkeypatch.setitem(meeting_app.app.config, "DATABASE", str(db_path))
    monkeypatch.setitem(meeting_app.app.config, "SECRET_KEY", "test-secret-key-at-least-16")
    monkeypatch.setitem(meeting_app.app.config, "ADMIN_PASSWORD", "test-admin-password")
    monkeypatch.setitem(meeting_app.app.config, "ADMIN_PASSWORD_HASH", "")

    with meeting_app.app.app_context():
        meeting_app.init_db()

    return meeting_app.app


@pytest.fixture
def client(app_instance):
    """Return an unauthenticated Flask test client."""
    return app_instance.test_client()


@pytest.fixture
def auth_client(app_instance):
    """Return a logged-in admin Flask test client."""
    client = app_instance.test_client()
    with client.session_transaction() as sess:
        sess["is_admin"] = True
    return client
