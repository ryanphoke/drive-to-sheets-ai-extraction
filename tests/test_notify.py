from __future__ import annotations

import pytest

from drive_extractor import notify
from drive_extractor.config import ConfigError, Settings
from drive_extractor.notify import Notifier, ReviewItem, SmtpSettings

ITEMS = [
    ReviewItem("invoice_brightline.pdf", "https://drive.google.com/file/d/a/view",
               "Totals don't add up: subtotal 450.00 + tax 37.13 = 487.13, but total is 512.13"),
    ReviewItem("flyer <draft>.pdf", "https://drive.google.com/file/d/b/view", "Not a recognized document type"),
]
SMTP = SmtpSettings("smtp.example.com", 587, "bot@example.com", "app-password", "bot@example.com",
                    ("office@example.org",))
SHEET = "https://docs.google.com/spreadsheets/d/sheet123"


class FakeResponse:
    def __init__(self, status: int = 200):
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")


@pytest.fixture
def slack_posts(monkeypatch):
    posts = []

    def fake_post(url, json, timeout):
        posts.append((url, json))
        return FakeResponse()

    monkeypatch.setattr(notify.requests, "post", fake_post)
    return posts


class FakeSMTP:
    sent: list = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, message):
        FakeSMTP.sent.append((self, message))


@pytest.fixture
def smtp_sent(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP.sent


def test_slack_message_lists_each_file_with_its_reason(slack_posts):
    Notifier("https://hooks.slack.com/services/T/B/X", sheet_url=SHEET).notify_review(ITEMS)

    (url, payload), = slack_posts
    text = payload["text"]
    assert url == "https://hooks.slack.com/services/T/B/X"
    assert text.startswith("*2 documents need review*")
    assert "<https://drive.google.com/file/d/a/view|invoice_brightline.pdf>: Totals don't add up" in text
    assert "flyer &lt;draft&gt;.pdf" in text  # Slack control characters escaped
    assert f"<{SHEET}|Open the Log tab>" in text


def test_email_is_sent_with_starttls(smtp_sent):
    Notifier(smtp=SMTP, sheet_url=SHEET).notify_review(ITEMS[:1])

    (server, message), = smtp_sent
    assert (server.host, server.port) == ("smtp.example.com", 587)
    assert server.calls == ["starttls", ("login", "bot@example.com", "app-password")]
    assert message["Subject"] == "[Document intake] 1 document needs review"
    assert message["To"] == "office@example.org"
    body = message.get_content()
    assert "invoice_brightline.pdf" in body and "Totals don't add up" in body and SHEET in body


def test_nothing_sent_when_nothing_needs_review(slack_posts, smtp_sent):
    Notifier("https://hooks.slack.com/x", SMTP).notify_review([])
    assert slack_posts == [] and smtp_sent == []


def test_failed_notification_is_logged_not_raised(monkeypatch, caplog, smtp_sent):
    monkeypatch.setattr(notify.requests, "post", lambda *a, **k: FakeResponse(500))
    Notifier("https://hooks.slack.com/x", SMTP).notify_review(ITEMS)
    assert "Could not send the Slack notification" in caplog.text
    assert len(smtp_sent) == 1  # email still goes out


def test_channels_describe_what_is_configured():
    assert Notifier().channels == []
    assert Notifier("https://hooks.slack.com/x", SMTP).channels == ["Slack", "email to office@example.org"]


# --------------------------------------------------------------------------- settings

BASE_ENV = {"GOOGLE_SERVICE_ACCOUNT_FILE": "sa.json", "INBOX_FOLDER_ID": "folder", "SPREADSHEET_ID": "sheet"}
NOTIFY_KEYS = ("SLACK_WEBHOOK_URL", "NOTIFY_EMAIL_TO", "SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME",
               "SMTP_PASSWORD", "NOTIFY_EMAIL_FROM", "CLOUD_RUN_JOB", "K_SERVICE", "LOG_FILE", "MAX_FILES_PER_RUN")


@pytest.fixture
def env(monkeypatch):
    for key in NOTIFY_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)
    return monkeypatch


def test_email_settings_from_env(env):
    env.setenv("NOTIFY_EMAIL_TO", "a@example.org, b@example.org")
    env.setenv("SMTP_HOST", "smtp.gmail.com")
    env.setenv("SMTP_USERNAME", "bot@example.com")
    env.setenv("SMTP_PASSWORD", "pw")
    settings = Settings.from_env(env_file=None)
    assert settings.smtp.recipients == ("a@example.org", "b@example.org")
    assert settings.smtp.port == 587 and settings.smtp.sender == "bot@example.com"


def test_email_without_smtp_details_is_a_config_error(env):
    env.setenv("NOTIFY_EMAIL_TO", "a@example.org")
    with pytest.raises(ConfigError, match="SMTP_HOST"):
        Settings.from_env(env_file=None)


def test_cloud_run_needs_no_key_file_and_logs_to_stdout(env):
    env.delenv("GOOGLE_SERVICE_ACCOUNT_FILE")
    env.setenv("CLOUD_RUN_JOB", "drive-extractor")
    settings = Settings.from_env(env_file=None)
    assert settings.service_account_file is None
    assert settings.log_file is None


def test_key_file_still_required_locally(env):
    env.delenv("GOOGLE_SERVICE_ACCOUNT_FILE")
    with pytest.raises(ConfigError, match="GOOGLE_SERVICE_ACCOUNT_FILE"):
        Settings.from_env(env_file=None)
