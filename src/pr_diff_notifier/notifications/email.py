from __future__ import annotations

import smtplib
import ssl
from collections.abc import Callable, Mapping
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from pr_diff_notifier.core.config import SmtpConfig
from pr_diff_notifier.core.models import DeliveryResult
from pr_diff_notifier.security.privacy import redact_secrets, sanitize_header_value
from pr_diff_notifier.security.sanitized_log import log_error, log_info

SmtpFactory = Callable[..., Any]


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
    msg["From"] = sanitize_header_value(smtp_config.email_user)
    msg["To"] = sanitize_header_value(smtp_config.to_address)
    msg["Subject"] = sanitize_header_value(redact_secrets(subject))
    if smtp_config.cc_address:
        msg["Cc"] = sanitize_header_value(smtp_config.cc_address)

    msg.attach(MIMEText(body, "html"))

    server: Any = None
    try:
        server = smtp_cls(
            smtp_config.server,
            smtp_config.port,
            timeout=smtp_config.timeout,
        )
        tls_context = ssl.create_default_context()
        server.ehlo()
        server.starttls(context=tls_context)
        server.ehlo()
        refused = server.send_message(msg)
        if isinstance(refused, Mapping) and len(refused) > 0:
            log_error("Failed to deliver email to all recipients.")
            return DeliveryResult(False, "Failed to deliver email to all recipients.")
        log_info("Email sent successfully!")
        return DeliveryResult(True, "Email sent successfully!")
    except Exception:
        log_error("Failed to send email.")
        return DeliveryResult(False, "Failed to send email.")
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                try:
                    server.close()
                except Exception:
                    pass
