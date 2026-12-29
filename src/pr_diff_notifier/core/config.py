from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from pr_diff_notifier.core.errors import ConfigurationError

DEFAULT_EXTENSION = "toml,kts,gradle,pro"

SCAN_REQUIRED = (
    "BUILD_REPOSITORY_LOCALPATH",
    "BUILD_SOURCEVERSION",
)
NOTIFICATION_REQUIRED = (
    "SMTP_SERVER",
    "SMTP_PORT",
    "EMAIL_USER",
)


def parse_extensions(raw_extensions: str | Iterable[str] | None = None) -> tuple[str, ...]:
    if raw_extensions is None:
        return tuple(DEFAULT_EXTENSION.split(","))
    if isinstance(raw_extensions, str):
        return tuple(ext.strip() for ext in raw_extensions.split(","))
    return tuple(str(ext).strip() for ext in raw_extensions)


def _missing(keys: Iterable[str], env: Mapping[str, str]) -> list[str]:
    return [key for key in keys if not env.get(key)]


@dataclass(frozen=True)
class ScanConfig:
    repository_path: str
    commit_hash: str
    base_branch: str
    source_branch: str
    extensions: tuple[str, ...]
    detail_enabled: bool = False


@dataclass(frozen=True)
class SmtpConfig:
    server: str
    port: int
    email_user: str
    to_address: str
    cc_address: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> SmtpConfig:
        source_env = os.environ if env is None else env
        port = validate_notification_environment(env=source_env)
        team_email = source_env.get("TEAM_EMAIL")
        to_address = source_env.get("CONFIG_REVIEW_TEAM") or team_email
        if not to_address:
            raise ConfigurationError("Missing required notification environment variables.")
        return cls(
            server=source_env["SMTP_SERVER"],
            port=port,
            email_user=source_env["EMAIL_USER"],
            to_address=to_address,
            cc_address=team_email,
        )


def validate_scan_environment(
    env: Mapping[str, str] | None = None,
    *,
    repository_path: str | None = None,
    commit_hash: str | None = None,
) -> tuple[str, str]:
    source_env = os.environ if env is None else env
    repo_dir = repository_path if repository_path is not None else source_env.get("BUILD_REPOSITORY_LOCALPATH")
    commit = commit_hash if commit_hash is not None else source_env.get("BUILD_SOURCEVERSION")
    if not repo_dir or not commit:
        raise ConfigurationError("Missing required environment variables.")
    if not os.path.isdir(repo_dir):
        raise ConfigurationError("Repository path is not available.")
    return repo_dir, commit


def validate_notification_environment(env: Mapping[str, str] | None = None) -> int:
    source_env = os.environ if env is None else env
    missing = _missing(NOTIFICATION_REQUIRED, source_env)
    if missing:
        raise ConfigurationError("Missing required notification environment variables.")
    if not (source_env.get("CONFIG_REVIEW_TEAM") or source_env.get("TEAM_EMAIL")):
        raise ConfigurationError("Missing required notification environment variables.")
    try:
        port = int(source_env["SMTP_PORT"])
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("SMTP port is invalid.") from exc
    if port <= 0 or port > 65535:
        raise ConfigurationError("SMTP port is invalid.")
    return port
