from __future__ import annotations

import smtplib
from collections.abc import Callable, Mapping
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from pr_diff_notifier.core.config import SmtpConfig
from pr_diff_notifier.core.models import DeliveryResult
from pr_diff_notifier.security.privacy import sanitize_header_value
from pr_diff_notifier.security.sanitized_log import log_error, log_info

SmtpFactory = Callable[[str, int], Any]


def send_email(
    subject: str,
    body: str,
    *,
    config: SmtpConfig | None = None,
    env: Mapping[str, str] | None = None,
    smtp_factory: SmtpFactory | None = None,
) -> DeliveryResult:
    smtp_config = config if config is not None else SmtpConfig.from_env(env=env)
    smtp_cls = smtplib.SMTP if smtp_factory is None else smtp_factory

    msg = MIMEMultipart()
    msg["From"] = smtp_config.email_user
    msg["To"] = smtp_config.to_address
    msg["Subject"] = sanitize_header_value(subject)
    if smtp_config.cc_address:
        msg["Cc"] = smtp_config.cc_address

    msg.attach(MIMEText(body, "html"))

    try:
        server = smtp_cls(smtp_config.server, smtp_config.port)
        server.starttls()
        server.send_message(msg)
        server.quit()
        log_info("Email sent successfully!")
        return DeliveryResult(True, "Email sent successfully!")
    except Exception:
        log_error("Failed to send email.")
        return DeliveryResult(False, "Failed to send email.")
