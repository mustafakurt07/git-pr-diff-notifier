import ssl
from unittest.mock import MagicMock, patch

from tests.conftest import decode_html_body


SMTP_ENV = {
    "SMTP_SERVER": "smtp.example.com",
    "SMTP_PORT": "587",
    "EMAIL_USER": "bot@example.com",
    "TEAM_EMAIL": "team@example.com",
    "CONFIG_REVIEW_TEAM": "config@example.com",
}


def test_send_email_builds_html_message_and_uses_smtp(reload_notifier):
    notifier = reload_notifier(**SMTP_ENV)
    smtp = MagicMock()

    with patch("pr_diff_tracker.smtplib.SMTP", return_value=smtp) as smtp_cls:
        result = notifier.send_email("[PR] development - Changes in Demo", "<p>Hello</p>")

    assert result.delivered is True
    assert result.message == "Email sent successfully!"

    smtp_cls.assert_called_once_with("smtp.example.com", 587, timeout=30.0)
    smtp.starttls.assert_called_once()
    tls_ctx = smtp.starttls.call_args.kwargs["context"]
    assert isinstance(tls_ctx, ssl.SSLContext)
    assert tls_ctx.verify_mode == ssl.CERT_REQUIRED
    assert tls_ctx.check_hostname is True
    smtp.send_message.assert_called_once()
    smtp.quit.assert_called_once_with()

    message = smtp.send_message.call_args[0][0]
    assert message["From"] == "bot@example.com"
    assert message["To"] == "config@example.com"
    assert message["Cc"] == "team@example.com"
    assert message["Subject"] == "[PR] development - Changes in Demo"
    assert message.get_payload()[0].get_content_type() == "text/html"
    assert decode_html_body(message) == "<p>Hello</p>"


def test_send_email_falls_back_to_team_email_when_review_team_missing(reload_notifier):
    env = dict(SMTP_ENV)
    env.pop("CONFIG_REVIEW_TEAM")
    notifier = reload_notifier(**env)
    smtp = MagicMock()

    with patch("pr_diff_tracker.smtplib.SMTP", return_value=smtp):
        notifier.send_email("subject", "<p>Body</p>")

    message = smtp.send_message.call_args[0][0]
    assert message["To"] == "team@example.com"
    assert message["Cc"] == "team@example.com"


def test_send_email_swallows_smtp_errors(reload_notifier, capsys):
    notifier = reload_notifier(**SMTP_ENV)

    with patch("pr_diff_tracker.smtplib.SMTP", side_effect=OSError("smtp down")):
        result = notifier.send_email("subject", "<p>Body</p>")

    captured = capsys.readouterr()
    assert result.delivered is False
    assert result.message == "Failed to send email."
    assert "Failed to send email." in captured.out
    assert "smtp down" not in captured.out


def test_send_email_does_not_login(reload_notifier):
    notifier = reload_notifier(**SMTP_ENV)
    smtp = MagicMock()

    with patch("pr_diff_tracker.smtplib.SMTP", return_value=smtp):
        notifier.send_email("subject", "<p>Body</p>")

    smtp.login.assert_not_called()
