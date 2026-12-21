import io
import json
import smtplib
from unittest.mock import MagicMock

import pytest
from PIL import Image
from werkzeug.security import generate_password_hash

import app as meeting_app

# ---------------------------------------------------------------------------
# Auth & Production Secret Validation (A1, B2)
# ---------------------------------------------------------------------------


def test_login_non_ascii_password_does_not_500(client):
    resp = client.post("/login", data={"password": "pásswörd-é-🚀"})
    assert resp.status_code == 200
    assert b"Invalid admin password" in resp.data


def test_login_success_and_logout(client):
    resp = client.post(
        "/login", data={"password": "test-admin-password"}, follow_redirects=False
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/dashboard")

    dash = client.get("/dashboard")
    assert dash.status_code == 200

    logout = client.post("/logout", follow_redirects=False)
    assert logout.status_code == 302
    assert logout.headers["Location"].endswith("/login")

    dash_after = client.get("/dashboard", follow_redirects=False)
    assert dash_after.status_code == 302
    assert dash_after.headers["Location"].endswith("/login")


def test_login_with_password_hash(client, app_instance, monkeypatch):
    pw_hash = generate_password_hash("süper-secret-pw-123")
    monkeypatch.setitem(app_instance.config, "ADMIN_PASSWORD_HASH", pw_hash)

    bad = client.post("/login", data={"password": "wrong"})
    assert bad.status_code == 200
    assert b"Invalid admin password" in bad.data

    good = client.post(
        "/login", data={"password": "süper-secret-pw-123"}, follow_redirects=False
    )
    assert good.status_code == 302
    assert good.headers["Location"].endswith("/dashboard")


def test_validate_production_config_rejects_defaults():
    prod_env = {"RENDER": "true"}

    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        meeting_app.validate_production_config(
            {
                "SECRET_KEY": meeting_app.DEFAULT_SECRET_KEY,
                "ADMIN_PASSWORD": "strong-password-1234",
                "ADMIN_PASSWORD_HASH": "",
            },
            env=prod_env,
        )

    with pytest.raises(RuntimeError, match="admin password"):
        meeting_app.validate_production_config(
            {
                "SECRET_KEY": "a-very-strong-random-secret-key",
                "ADMIN_PASSWORD": meeting_app.DEFAULT_ADMIN_PASSWORD,
                "ADMIN_PASSWORD_HASH": "",
            },
            env=prod_env,
        )

    with pytest.raises(RuntimeError, match="admin password"):
        meeting_app.validate_production_config(
            {
                "SECRET_KEY": "a-very-strong-random-secret-key",
                "ADMIN_PASSWORD": "short",
                "ADMIN_PASSWORD_HASH": "",
            },
            env=prod_env,
        )


def test_validate_production_config_accepts_strong_or_hashed():
    prod_env = {"FLASK_ENV": "production"}
    meeting_app.validate_production_config(
        {
            "SECRET_KEY": "a-very-strong-random-secret-key",
            "ADMIN_PASSWORD": "strong-password-1234",
            "ADMIN_PASSWORD_HASH": "",
        },
        env=prod_env,
    )
    meeting_app.validate_production_config(
        {
            "SECRET_KEY": "a-very-strong-random-secret-key",
            "ADMIN_PASSWORD": "",
            "ADMIN_PASSWORD_HASH": generate_password_hash("any-pw"),
        },
        env=prod_env,
    )


def test_validate_production_config_noop_in_dev():
    meeting_app.validate_production_config(
        {
            "SECRET_KEY": meeting_app.DEFAULT_SECRET_KEY,
            "ADMIN_PASSWORD": meeting_app.DEFAULT_ADMIN_PASSWORD,
            "ADMIN_PASSWORD_HASH": "",
        },
        env={},
    )


# ---------------------------------------------------------------------------
# Meeting CRUD, Validation, Duplicate, Cancel (A2, A4)
# ---------------------------------------------------------------------------


def _create_participant(auth_client, **overrides):
    data = {
        "name": "Alice Smith",
        "whatsapp_number": "+15551234567",
        "email": "alice@example.com",
        "telegram_chat_id": "123456789",
        "notify_email": "1",
        "notify_whatsapp": "1",
        "notify_telegram": "1",
    }
    data.update(overrides)
    resp = auth_client.post("/participants/add", data=data, follow_redirects=False)
    assert resp.status_code == 302
    with meeting_app.app.app_context():
        row = meeting_app.get_db().execute(
            "SELECT id FROM participants ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row["id"]


def _create_meeting(auth_client, participant_ids=None, **overrides):
    data = {
        "meeting_type": "Meeting",
        "title": "Weekly Sync",
        "meeting_date": "2026-12-30",
        "meeting_time": "14:30",
        "duration": "60",
        "platform": "Google Meet",
        "meeting_link": "https://meet.google.com/abc-defg-hij",
        "agenda": "Review roadmap",
    }
    data.update(overrides)
    if participant_ids:
        data["participant_ids"] = [str(pid) for pid in participant_ids]
    resp = auth_client.post("/meetings/create", data=data, follow_redirects=False)
    assert resp.status_code == 302
    with meeting_app.app.app_context():
        row = meeting_app.get_db().execute(
            "SELECT id FROM meetings ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row["id"]


def test_meeting_create_edit_duplicate_cancel_flow(auth_client):
    pid = _create_participant(auth_client)
    mid = _create_meeting(auth_client, participant_ids=[pid], platform="Jitsi Meet", meeting_link="")

    with meeting_app.app.app_context():
        row = meeting_app.get_meeting_or_404(mid)
        assert row["meeting_link"].startswith(f"https://meet.jit.si/MeetingPanel-{mid}-")

    # Edit preserves Jitsi link and updates title
    resp = auth_client.post(
        f"/meetings/{mid}/edit",
        data={
            "meeting_type": "Webinar",
            "title": "Updated Sync",
            "meeting_date": "2026-12-31",
            "meeting_time": "15:00",
            "duration": "45",
            "platform": "Jitsi Meet",
            "meeting_link": "",
            "agenda": "Updated agenda",
            "participant_ids": [str(pid)],
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302

    # Duplicate creates a new meeting with a fresh Jitsi link
    dup_resp = auth_client.post(
        f"/meetings/{mid}/duplicate",
        data={
            "meeting_type": "Webinar",
            "title": "Duplicated Sync",
            "meeting_date": "2027-01-05",
            "meeting_time": "15:00",
            "duration": "45",
            "platform": "Jitsi Meet",
            "meeting_link": "",
            "agenda": "Updated agenda",
            "participant_ids": [str(pid)],
        },
        follow_redirects=False,
    )
    assert dup_resp.status_code == 302

    # Cancel original
    cancel_resp = auth_client.post(f"/meetings/{mid}/cancel", follow_redirects=True)
    assert cancel_resp.status_code == 200
    assert b"Meeting Cancelled:" in cancel_resp.data
    assert f"/meetings/{mid}/send-all".encode() not in cancel_resp.data
    assert f"/meetings/{mid}/send-poster".encode() not in cancel_resp.data


@pytest.mark.parametrize(
    "overrides,expected_msg",
    [
        ({"meeting_type": "Invalid"}, b"valid meeting type"),
        ({"title": "   "}, b"title is required"),
        ({"title": "x" * 201}, b"at most 200"),
        ({"meeting_date": "2026-99-99"}, b"valid meeting date"),
        ({"meeting_time": "25:99"}, b"valid meeting time"),
        ({"duration": "999"}, b"valid meeting duration"),
        ({"platform": "Zoom"}, b"valid meeting platform"),
        ({"meeting_link": "http://insecure.example.com"}, b"valid https:// URL"),
        ({"meeting_link": "javascript:alert(1)"}, b"valid https:// URL"),
        ({"agenda": "a" * 5001}, b"at most 5000"),
    ],
)
def test_meeting_form_validation_rejects_invalid_inputs(auth_client, overrides, expected_msg):
    data = {
        "meeting_type": "Meeting",
        "title": "Valid Title",
        "meeting_date": "2026-12-30",
        "meeting_time": "10:00",
        "duration": "60",
        "platform": "Google Meet",
        "meeting_link": "https://meet.google.com/abc-defg-hij",
        "agenda": "Agenda",
    }
    data.update(overrides)
    resp = auth_client.post("/meetings/create", data=data)
    assert resp.status_code == 200
    assert expected_msg in resp.data


def test_meeting_title_newlines_are_stripped(auth_client):
    mid = _create_meeting(auth_client, title="Hello\r\nBcc: evil@example.com")
    with meeting_app.app.app_context():
        row = meeting_app.get_meeting_or_404(mid)
        assert "\r" not in row["title"]
        assert "\n" not in row["title"]
        assert row["title"] == "Hello Bcc: evil@example.com"


# ---------------------------------------------------------------------------
# Cancelled Meeting Send Guard & Notification Delivery (A2, A4, A9)
# ---------------------------------------------------------------------------


def test_cancelled_meeting_blocks_all_send_routes(auth_client, monkeypatch):
    pid = _create_participant(auth_client)
    mid = _create_meeting(auth_client, participant_ids=[pid])
    auth_client.post(f"/meetings/{mid}/cancel")

    send_email_mock = MagicMock()
    send_tg_mock = MagicMock()
    monkeypatch.setattr(meeting_app, "send_meeting_emails", send_email_mock)
    monkeypatch.setattr(meeting_app, "send_telegram_messages", send_tg_mock)
    monkeypatch.setenv("GMAIL_USER", "bot@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "app-password")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:token")

    for path in (
        f"/meetings/{mid}/send-all",
        f"/meetings/{mid}/send-poster",
        f"/meetings/{mid}/send-email",
    ):
        resp = auth_client.post(path, follow_redirects=True)
        assert resp.status_code == 200
        assert b"Cannot send notifications for a cancelled meeting." in resp.data

    assert send_email_mock.call_count == 0
    assert send_tg_mock.call_count == 0


def test_send_meeting_emails_sanitizes_headers_and_handles_smtp():
    sent_messages = []

    class FakeSMTP:
        def __init__(self, host, port, context=None, timeout=None):
            self.logged_in = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, pw):
            self.logged_in = True

        def send_message(self, msg):
            sent_messages.append(msg)

    meeting = {"meeting_type": "Meeting", "title": "Sync\r\nInjected: bad"}
    recipients = [
        {"id": 1, "email": "alice@example.com"},
        {"id": 2, "email": ""},
    ]
    results = meeting_app.send_meeting_emails(
        meeting,
        recipients,
        "Hello body",
        "sender@example.com",
        "secret",
        smtp_cls=FakeSMTP,
        poster_bytes=b"PNGDATA",
        poster_filename="poster.png",
    )

    assert results[1] == ("sent", "")
    assert results[2][0] == "failed"
    assert len(sent_messages) == 1
    assert sent_messages[0]["Subject"] == "Meeting: Sync Injected: bad"


def test_send_meeting_emails_handles_smtp_login_failure():
    class FailingSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, pw):
            raise smtplib.SMTPAuthenticationError(535, b"Bad credentials")

    results = meeting_app.send_meeting_emails(
        {"meeting_type": "Meeting", "title": "Test"},
        [{"id": 1, "email": "alice@example.com"}],
        "Body",
        "sender@example.com",
        "bad",
        smtp_cls=FailingSMTP,
    )
    assert results[1][0] == "failed"
    assert "SMTP connection/login failed" in results[1][1]


def test_send_telegram_messages_text_and_photo():
    calls = []

    class FakeResp:
        def __init__(self, payload):
            self._data = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None, context=None):
        calls.append(req.full_url)
        return FakeResp({"ok": True})

    recipients = [
        {"id": 1, "telegram_chat_id": "12345"},
        {"id": 2, "telegram_chat_id": ""},
    ]
    text_results = meeting_app.send_telegram_messages(
        recipients, "Hello TG", "BOT_TOKEN", urlopen_fn=fake_urlopen
    )
    assert text_results[1] == ("sent", "")
    assert text_results[2][0] == "failed"
    assert calls[-1].endswith("/sendMessage")

    photo_results = meeting_app.send_telegram_messages(
        [recipients[0]],
        "Caption",
        "BOT_TOKEN",
        poster_bytes=b"\x89PNG",
        poster_filename="p.png",
        urlopen_fn=fake_urlopen,
    )
    assert photo_results[1] == ("sent", "")
    assert calls[-1].endswith("/sendPhoto")


# ---------------------------------------------------------------------------
# Participant CRUD & CSV Import (A4, A9)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides,expected_msg",
    [
        ({"name": ""}, b"name is required"),
        ({"email": "not-an-email"}, b"valid email"),
        ({"whatsapp_number": "123"}, b"valid WhatsApp"),
        ({"telegram_chat_id": "bad id!"}, b"valid Telegram Chat ID"),
    ],
)
def test_participant_form_validation(auth_client, overrides, expected_msg):
    data = {
        "name": "Bob",
        "whatsapp_number": "+15551234567",
        "email": "bob@example.com",
        "telegram_chat_id": "987654",
    }
    data.update(overrides)
    resp = auth_client.post("/participants/add", data=data)
    assert resp.status_code == 200
    assert expected_msg in resp.data


def test_participant_crud_and_csv_import(auth_client):
    pid = _create_participant(auth_client, name="Carol")
    edit_resp = auth_client.post(
        f"/participants/{pid}/edit",
        data={
            "name": "Carol Updated",
            "whatsapp_number": "+15550001111",
            "email": "carol@example.com",
            "telegram_chat_id": "@carol_user",
            "notify_email": "1",
        },
        follow_redirects=False,
    )
    assert edit_resp.status_code == 302

    # CSV with UTF-8 BOM, header variants, one valid row, two invalid rows
    csv_body = (
        "\ufeffName,Phone,Email,Chat ID,Notify by Email\n"
        "Dave,+15552223333,dave@example.com,555111,yes\n"
        ",+15552223333,missingname@example.com,555112,yes\n"
        "Eve,+15552223333,not-an-email,555113,yes\n"
    ).encode("utf-8")
    imp_resp = auth_client.post(
        "/participants/import",
        data={"csv_file": (io.BytesIO(csv_body), "people.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert imp_resp.status_code == 200
    assert b"Imported 1 participant(s). Skipped 2 invalid row(s)." in imp_resp.data

    del_resp = auth_client.post(f"/participants/{pid}/delete", follow_redirects=True)
    assert del_resp.status_code == 200
    assert b"Deleted participant" in del_resp.data


# ---------------------------------------------------------------------------
# ICS, Links, and Poster Generation (A9)
# ---------------------------------------------------------------------------


def test_ics_links_and_poster_endpoints(auth_client):
    mid = _create_meeting(auth_client, title="Design Review, Q4; Part 1")

    ics_resp = auth_client.get(f"/meetings/{mid}/ics")
    assert ics_resp.status_code == 200
    assert ics_resp.mimetype == "text/calendar"
    ics_text = ics_resp.data.decode("utf-8")
    assert "BEGIN:VCALENDAR" in ics_text
    assert "SUMMARY:Meeting: Design Review\\, Q4\\; Part 1" in ics_text
    assert "TRIGGER:-P1D" in ics_text
    assert "TRIGGER:-PT30M" in ics_text

    poster_resp = auth_client.get(f"/meetings/{mid}/poster")
    assert poster_resp.status_code == 200
    assert poster_resp.mimetype == "image/png"
    img = Image.open(io.BytesIO(poster_resp.data))
    assert img.size == (1080, 1080)

    assert meeting_app.build_whatsapp_link("+1 (555) 123-4567", "Hi there") == (
        "https://wa.me/15551234567?text=Hi%20there"
    )
    assert meeting_app.build_whatsapp_link("", "Hi") is None
    assert meeting_app.build_mailto_link("a@b.com", "Subj", "Body").startswith(
        "mailto:a@b.com?subject=Subj&body=Body"
    )
    assert meeting_app.build_mailto_link("", "Subj", "Body") is None
