from __future__ import annotations

from pr_diff_notifier.security.privacy import redact_secrets


def _sanitize(message: object) -> str:
    if message is None:
        return ""
    return redact_secrets(str(message)).replace("\r", " ").replace("\n", " ")


def log_info(message: object) -> None:
    print(_sanitize(message))


def log_error(message: object) -> None:
    print(_sanitize(message))
