from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from pr_diff_notifier.core.errors import ConfigurationError
from pr_diff_notifier.core.git_client import (
    DEFAULT_COPY_DETECTION,
    DEFAULT_COPY_THRESHOLD,
    DEFAULT_MAX_OUTPUT_BYTES,
    DEFAULT_RENAME_THRESHOLD,
    VALID_COPY_DETECTION_MODES,
)

DEFAULT_EXTENSION = "toml,kts,gradle,pro"

DEFAULT_MAX_GIT_OUTPUT_BYTES = DEFAULT_MAX_OUTPUT_BYTES
DEFAULT_MAX_CHANGED_FILES = 500
DEFAULT_MAX_DIFF_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_DIFF_LINES = 5000
DEFAULT_MAX_REPORT_BYTES = 512 * 1024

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


def _parse_positive_int(
    raw_value: object,
    default: int,
    label: str,
) -> int:
    if raw_value is None or str(raw_value).strip() == "":
        return default
    if isinstance(raw_value, bool):
        raise ConfigurationError(f"{label} is invalid.")
    try:
        parsed = int(str(raw_value).strip())
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"{label} is invalid.") from exc
    if parsed <= 0:
        raise ConfigurationError(f"{label} is invalid.")
    return parsed


def _parse_threshold(
    raw_value: object,
    default: int,
    label: str,
) -> int:
    if raw_value is None or str(raw_value).strip() == "":
        return default
    if isinstance(raw_value, bool):
        raise ConfigurationError(f"{label} is invalid.")
    try:
        parsed = int(str(raw_value).strip())
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"{label} is invalid.") from exc
    if not (0 <= parsed <= 100):
        raise ConfigurationError(f"{label} is invalid.")
    return parsed


@dataclass(frozen=True)
class CopyDetectionConfig:
    mode: str = DEFAULT_COPY_DETECTION
    rename_threshold: int = DEFAULT_RENAME_THRESHOLD
    copy_threshold: int = DEFAULT_COPY_THRESHOLD

    def __post_init__(self) -> None:
        normalized_mode = str(self.mode).strip().lower()
        if normalized_mode not in VALID_COPY_DETECTION_MODES:
            raise ConfigurationError("Copy detection mode is invalid.")
        object.__setattr__(self, "mode", normalized_mode)
        if isinstance(self.rename_threshold, bool) or not (0 <= self.rename_threshold <= 100):
            raise ConfigurationError("Rename threshold is invalid.")
        if isinstance(self.copy_threshold, bool) or not (0 <= self.copy_threshold <= 100):
            raise ConfigurationError("Copy threshold is invalid.")

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        mode: str | None = None,
        rename_threshold: int | None = None,
        copy_threshold: int | None = None,
    ) -> CopyDetectionConfig:
        source_env = os.environ if env is None else env
        raw_mode = mode if mode is not None else source_env.get("PR_COPY_DETECTION")
        resolved_mode = (
            DEFAULT_COPY_DETECTION
            if raw_mode is None or str(raw_mode).strip() == ""
            else str(raw_mode).strip().lower()
        )
        resolved_rename = _parse_threshold(
            rename_threshold
            if rename_threshold is not None
            else source_env.get("PR_RENAME_THRESHOLD"),
            DEFAULT_RENAME_THRESHOLD,
            "Rename threshold",
        )
        resolved_copy = _parse_threshold(
            copy_threshold
            if copy_threshold is not None
            else source_env.get("PR_COPY_THRESHOLD"),
            DEFAULT_COPY_THRESHOLD,
            "Copy threshold",
        )
        return cls(
            mode=resolved_mode,
            rename_threshold=resolved_rename,
            copy_threshold=resolved_copy,
        )


@dataclass(frozen=True)
class ScanLimits:
    max_git_output_bytes: int = DEFAULT_MAX_GIT_OUTPUT_BYTES
    max_changed_files: int = DEFAULT_MAX_CHANGED_FILES
    max_diff_bytes: int = DEFAULT_MAX_DIFF_BYTES
    max_diff_lines: int = DEFAULT_MAX_DIFF_LINES
    max_report_bytes: int = DEFAULT_MAX_REPORT_BYTES

    def __post_init__(self) -> None:
        for attr, label in (
            ("max_git_output_bytes", "Git output limit"),
            ("max_changed_files", "Changed files limit"),
            ("max_diff_bytes", "Diff bytes limit"),
            ("max_diff_lines", "Diff lines limit"),
            ("max_report_bytes", "Report size limit"),
        ):
            value = getattr(self, attr)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ConfigurationError(f"{label} is invalid.")

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        max_git_output_bytes: int | None = None,
        max_changed_files: int | None = None,
        max_diff_bytes: int | None = None,
        max_diff_lines: int | None = None,
        max_report_bytes: int | None = None,
    ) -> ScanLimits:
        source_env = os.environ if env is None else env
        return cls(
            max_git_output_bytes=_parse_positive_int(
                max_git_output_bytes
                if max_git_output_bytes is not None
                else source_env.get("GIT_MAX_OUTPUT_BYTES"),
                DEFAULT_MAX_GIT_OUTPUT_BYTES,
                "Git output limit",
            ),
            max_changed_files=_parse_positive_int(
                max_changed_files
                if max_changed_files is not None
                else source_env.get("PR_MAX_CHANGED_FILES"),
                DEFAULT_MAX_CHANGED_FILES,
                "Changed files limit",
            ),
            max_diff_bytes=_parse_positive_int(
                max_diff_bytes
                if max_diff_bytes is not None
                else source_env.get("PR_MAX_DIFF_BYTES"),
                DEFAULT_MAX_DIFF_BYTES,
                "Diff bytes limit",
            ),
            max_diff_lines=_parse_positive_int(
                max_diff_lines
                if max_diff_lines is not None
                else source_env.get("PR_MAX_DIFF_LINES"),
                DEFAULT_MAX_DIFF_LINES,
                "Diff lines limit",
            ),
            max_report_bytes=_parse_positive_int(
                max_report_bytes
                if max_report_bytes is not None
                else source_env.get("PR_MAX_REPORT_BYTES"),
                DEFAULT_MAX_REPORT_BYTES,
                "Report size limit",
            ),
        )


@dataclass(frozen=True)
class ScanConfig:
    repository_path: str
    commit_hash: str
    base_branch: str
    source_branch: str
    extensions: tuple[str, ...]
    detail_enabled: bool = False
    include_authors: bool | None = None
    include_commit_messages: bool | None = None
    git_timeout_seconds: float | None = None
    copy_detection: CopyDetectionConfig = field(default_factory=CopyDetectionConfig)
    limits: ScanLimits = field(default_factory=ScanLimits)
    path_rules: object | None = None
    policy_config: object | None = None
    operator_rule_ids: frozenset[str] = frozenset()
    operator_global_exclude: tuple[str, ...] = ()
    dry_run: bool = False
    notify_enabled: bool = True
    scan_context: object | None = None


DEFAULT_SMTP_TIMEOUT_SECONDS = 30.0
MAX_SMTP_TIMEOUT_SECONDS = 300.0


def parse_smtp_timeout(raw_value: object = None) -> float:
    import math

    if raw_value is None or str(raw_value).strip() == "":
        return DEFAULT_SMTP_TIMEOUT_SECONDS
    if isinstance(raw_value, bool):
        raise ConfigurationError("SMTP_TIMEOUT is invalid.")
    try:
        parsed = float(str(raw_value).strip())
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("SMTP_TIMEOUT is invalid.") from exc
    if not math.isfinite(parsed) or parsed <= 0 or parsed > MAX_SMTP_TIMEOUT_SECONDS:
        raise ConfigurationError("SMTP_TIMEOUT is invalid.")
    return parsed


@dataclass(frozen=True)
class SmtpConfig:
    server: str
    port: int
    email_user: str
    to_address: str
    cc_address: str | None = None
    timeout: float = DEFAULT_SMTP_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> SmtpConfig:
        source_env = os.environ if env is None else env
        port = validate_notification_environment(env=source_env)
        timeout = parse_smtp_timeout(source_env.get("SMTP_TIMEOUT"))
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
            timeout=timeout,
        )


def validate_repository_path(repository_path: str | None) -> str:
    if not repository_path or not str(repository_path).strip():
        raise ConfigurationError("Missing required repository path.")
    resolved = os.path.abspath(str(repository_path))
    if not os.path.isdir(resolved):
        raise ConfigurationError("Repository path is not available.")
    return resolved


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
