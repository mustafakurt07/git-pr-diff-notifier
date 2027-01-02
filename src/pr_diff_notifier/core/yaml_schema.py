from __future__ import annotations

import os
import re
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from pr_diff_notifier.core.config import (
    DEFAULT_MAX_CHANGED_FILES,
    DEFAULT_MAX_DIFF_BYTES,
    DEFAULT_MAX_DIFF_LINES,
    DEFAULT_MAX_GIT_OUTPUT_BYTES,
    DEFAULT_MAX_REPORT_BYTES,
)
from pr_diff_notifier.core.errors import ConfigurationError
from pr_diff_notifier.core.git_client import (
    DEFAULT_COPY_THRESHOLD,
    DEFAULT_RENAME_THRESHOLD,
)
from pr_diff_notifier.core.models import FileChangeStatus
from pr_diff_notifier.security.privacy import REDACTED, normalize_hostname

DEFAULT_CONFIG_FILENAME = ".pr-diff-notifier.yml"
CURRENT_SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSIONS = frozenset({CURRENT_SCHEMA_VERSION})

MAX_CONFIG_FILE_BYTES = 128 * 1024
MAX_YAML_DEPTH = 12
MAX_YAML_NODES = 2000

_SLUG_PATTERN = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
_ENV_REF_PATTERN = re.compile(r"\Aenv:([A-Z][A-Z0-9_]{1,63})\Z")
_DISALLOWED_EXPR_MARKERS = ("$(", "${", "`", "{{", "}}", "<%", "%>")

_ALLOWED_YAML_TAGS = frozenset(
    {
        "tag:yaml.org,2002:map",
        "tag:yaml.org,2002:seq",
        "tag:yaml.org,2002:str",
        "tag:yaml.org,2002:int",
        "tag:yaml.org,2002:float",
        "tag:yaml.org,2002:bool",
        "tag:yaml.org,2002:null",
    }
)

APPROVED_CREDENTIAL_ENV_VARS = frozenset(
    {
        "EMAIL_USER",
        "SMTP_USERNAME",
        "SMTP_PASSWORD",
        "PR_NOTIFIER_SMTP_USER",
        "PR_NOTIFIER_SMTP_PASSWORD",
        "PR_NOTIFIER_WEBHOOK_SECRET",
        "PR_NOTIFIER_WEBHOOK_TOKEN",
        "PR_NOTIFIER_SLACK_WEBHOOK_URL",
        "PR_NOTIFIER_TEAMS_WEBHOOK_URL",
    }
)


class RuleSeverity(str, Enum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RuleAction(str, Enum):
    NOTIFY = "notify"
    WARN = "warn"
    FAIL = "fail"
    AUDIT = "audit"


class DestinationType(str, Enum):
    EMAIL = "email"
    WEBHOOK = "webhook"
    SLACK = "slack"
    TEAMS = "teams"


class ReportMode(str, Enum):
    SUMMARY = "summary"
    DETAILED = "detailed"


class CopyDetectionMode(str, Enum):
    HARDER = "harder"
    MODIFIED = "modified"
    OFF = "off"


class SecretValue:
    """Opaque wrapper that prevents accidental secret exposure via str() or repr()."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def get_secret_value(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return REDACTED

    def __str__(self) -> str:
        return REDACTED


def validate_credential_ref(
    ref: str,
    *,
    approved_env_vars: frozenset[str] = APPROVED_CREDENTIAL_ENV_VARS,
) -> str:
    match = _ENV_REF_PATTERN.fullmatch(ref.strip())
    if not match:
        raise ValueError(
            "Credential fields must use an approved env:<VAR_NAME> reference."
        )
    env_var = match.group(1)
    if env_var not in approved_env_vars:
        raise ValueError(
            f"Environment variable reference '{env_var}' is not in the approved credential allowlist."
        )
    return f"env:{env_var}"


def resolve_credential_ref(
    ref: str,
    *,
    env: Mapping[str, str] | None = None,
    approved_env_vars: frozenset[str] = APPROVED_CREDENTIAL_ENV_VARS,
) -> SecretValue:
    validated = validate_credential_ref(ref, approved_env_vars=approved_env_vars)
    env_var = validated.split(":", 1)[1]
    source_env = os.environ if env is None else env
    value = source_env.get(env_var)
    if not value:
        raise ConfigurationError(
            f"Required credential environment variable '{env_var}' is not set."
        )
    return SecretValue(value)


def _reject_executable_expression(value: str, field_label: str) -> str:
    if "\0" in value:
        raise ValueError(f"{field_label} cannot contain NUL bytes.")
    for marker in _DISALLOWED_EXPR_MARKERS:
        if marker in value:
            raise ValueError(
                f"{field_label} contains disallowed template or executable expression syntax."
            )
    return value


def _validate_glob_pattern(pattern: str) -> str:
    cleaned = pattern.strip()
    if not cleaned:
        raise ValueError("Glob pattern cannot be empty.")
    _reject_executable_expression(cleaned, "Glob pattern")
    if "\\" in cleaned:
        raise ValueError("Glob patterns must use POSIX '/' separators.")
    if cleaned.startswith("/"):
        raise ValueError("Glob patterns must be repository-relative (no leading '/').")
    segments = cleaned.split("/")
    if any(seg == ".." for seg in segments):
        raise ValueError("Glob patterns cannot contain '..' path traversal segments.")
    return cleaned


def _glob_segment_to_regex(segment: str) -> str:
    parts: list[str] = []
    for char in segment:
        if char == "*":
            parts.append("[^/]*")
        elif char == "?":
            parts.append("[^/]")
        else:
            parts.append(re.escape(char))
    return "".join(parts)


def match_glob_pattern(path: str, pattern: str) -> bool:
    """Match a POSIX repo-relative path against a glob pattern with deterministic semantics.

    Semantics:
    - `/` separates path segments.
    - `*` matches zero or more characters within a single path segment (not `/`).
    - `?` matches exactly one character within a single path segment (not `/`).
    - `**` as a full segment matches zero or more directory segments.
    """
    norm_path = path.lstrip("/")
    path_segments = norm_path.split("/")
    pattern_segments = pattern.split("/")

    memo: dict[tuple[int, int], bool] = {}

    def _match(pi: int, gi: int) -> bool:
        key = (pi, gi)
        if key in memo:
            return memo[key]

        if gi == len(pattern_segments):
            result = pi == len(path_segments)
        elif pattern_segments[gi] == "**":
            # Match zero segments OR consume one path segment and stay on **
            result = _match(pi, gi + 1) or (
                pi < len(path_segments) and _match(pi + 1, gi)
            )
        elif pi == len(path_segments):
            result = False
        else:
            seg_regex = _glob_segment_to_regex(pattern_segments[gi])
            result = bool(
                re.fullmatch(seg_regex, path_segments[pi], flags=re.DOTALL)
            ) and _match(pi + 1, gi + 1)

        memo[key] = result
        return result

    return _match(0, 0)


class _StrictBaseModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PathMatchConfig(_StrictBaseModel):
    include: tuple[StrictStr, ...] = ()
    exclude: tuple[StrictStr, ...] = ()
    extensions: tuple[StrictStr, ...] = ()

    @field_validator("include", "exclude")
    @classmethod
    def _validate_patterns(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_validate_glob_pattern(item) for item in values)

    @field_validator("extensions")
    @classmethod
    def _validate_extensions(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        for raw in values:
            _reject_executable_expression(raw, "Extension")
            ext = raw.strip().lstrip(".").lower()
            if not ext or "/" in ext or "\\" in ext:
                raise ValueError(f"Invalid extension entry: {raw!r}")
            cleaned.append(ext)
        return tuple(cleaned)


class RuleConditionsConfig(_StrictBaseModel):
    binary_only: StrictBool | None = None
    mode_change_only: StrictBool | None = None
    min_changed_lines: StrictInt | None = Field(default=None, ge=1)


_STATUS_LABEL_TO_ENUM = {
    "a": "A",
    "added": "A",
    "m": "M",
    "modified": "M",
    "d": "D",
    "deleted": "D",
    "r": "R",
    "renamed": "R",
    "c": "C",
    "copied": "C",
    "t": "T",
    "type-changed": "T",
    "type_changed": "T",
}


class RuleConfig(_StrictBaseModel):
    id: StrictStr
    name: StrictStr
    description: StrictStr | None = None
    enabled: StrictBool = True
    paths: PathMatchConfig
    statuses: tuple[FileChangeStatus, ...] = ()
    conditions: RuleConditionsConfig | None = None
    severity: RuleSeverity = RuleSeverity.MEDIUM
    actions: tuple[RuleAction, ...] = (RuleAction.NOTIFY,)
    destinations: tuple[StrictStr, ...] = ()

    @field_validator("statuses", mode="before")
    @classmethod
    def _normalize_statuses(cls, values: Any) -> Any:
        if values is None:
            return ()
        if not isinstance(values, (list, tuple)):
            raise ValueError("statuses must be a list of file statuses.")
        normalized: list[FileChangeStatus] = []
        seen: set[FileChangeStatus] = set()
        for item in values:
            if isinstance(item, FileChangeStatus):
                status = item
            elif isinstance(item, str):
                code = _STATUS_LABEL_TO_ENUM.get(item.strip().lower())
                if code is None:
                    raise ValueError(f"Unsupported file status condition: {item!r}")
                status = FileChangeStatus(code)
            else:
                raise ValueError("File status entries must be strings.")
            if status not in seen:
                seen.add(status)
                normalized.append(status)
        return tuple(normalized)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if not _SLUG_PATTERN.fullmatch(value):
            raise ValueError("Rule id must be a lowercase slug (a-z, 0-9, ., _, -).")
        return value

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Rule name cannot be empty.")
        return _reject_executable_expression(cleaned, "Rule name")

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _reject_executable_expression(value, "Rule description")

    @field_validator("actions")
    @classmethod
    def _validate_actions(cls, values: tuple[RuleAction, ...]) -> tuple[RuleAction, ...]:
        if not values:
            raise ValueError("Rule must specify at least one action.")
        return values

    @model_validator(mode="after")
    def _require_match_selector(self) -> RuleConfig:
        if not self.paths.include and not self.paths.extensions:
            raise ValueError(
                f"Rule '{self.id}' must define at least one include glob or extension."
            )
        return self


class DestinationConfig(_StrictBaseModel):
    id: StrictStr
    type: DestinationType = DestinationType.EMAIL
    enabled: StrictBool = True
    to: tuple[StrictStr, ...] = ()
    cc: tuple[StrictStr, ...] = ()
    smtp_server: StrictStr | None = None
    smtp_port: StrictInt | None = Field(default=None, ge=1, le=65535)
    from_address: StrictStr | None = None
    username_ref: StrictStr | None = None
    password_ref: StrictStr | None = None
    endpoint_ref: StrictStr | None = None
    secret_ref: StrictStr | None = None

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if not _SLUG_PATTERN.fullmatch(value):
            raise ValueError("Destination id must be a lowercase slug.")
        return value

    @field_validator("smtp_server")
    @classmethod
    def _validate_smtp_server(cls, value: str | None) -> str | None:
        if value is None:
            return None
        host = normalize_hostname(value)
        if not host:
            raise ValueError("Invalid smtp_server hostname.")
        return host

    @field_validator("to", "cc")
    @classmethod
    def _validate_email_lists(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        for item in values:
            _reject_executable_expression(item, "Email recipient")
            addr = item.strip()
            if not addr or "@" not in addr or "\r" in addr or "\n" in addr:
                raise ValueError("Invalid email address in destination configuration.")
            cleaned.append(addr)
        return tuple(cleaned)

    @field_validator("from_address")
    @classmethod
    def _validate_from_address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        _reject_executable_expression(value, "from_address")
        addr = value.strip()
        if not addr or "@" not in addr or "\r" in addr or "\n" in addr:
            raise ValueError("Invalid from_address email.")
        return addr

    @field_validator("username_ref", "password_ref", "endpoint_ref", "secret_ref")
    @classmethod
    def _validate_secret_refs(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_credential_ref(value)


class NotificationsConfig(_StrictBaseModel):
    destinations: tuple[DestinationConfig, ...] = ()

    @model_validator(mode="after")
    def _unique_destination_ids(self) -> NotificationsConfig:
        seen: set[str] = set()
        for dest in self.destinations:
            if dest.id in seen:
                raise ValueError(f"Duplicate notification destination id: '{dest.id}'.")
            seen.add(dest.id)
        return self


class PrivacyConfig(_StrictBaseModel):
    report_mode: ReportMode = ReportMode.SUMMARY
    redact_secrets: StrictBool = True
    include_authors: StrictBool = False
    include_commit_messages: StrictBool = False
    trusted_hosts: tuple[StrictStr, ...] = ()

    @field_validator("trusted_hosts")
    @classmethod
    def _validate_hosts(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for item in values:
            host = normalize_hostname(item)
            if not host:
                raise ValueError(f"Invalid trusted host: {item!r}")
            normalized.append(host)
        return tuple(normalized)


class GitSettingsConfig(_StrictBaseModel):
    base_branch: StrictStr | None = None
    copy_detection: CopyDetectionMode = CopyDetectionMode.HARDER
    rename_threshold: StrictInt = Field(default=DEFAULT_RENAME_THRESHOLD, ge=0, le=100)
    copy_threshold: StrictInt = Field(default=DEFAULT_COPY_THRESHOLD, ge=0, le=100)
    command_timeout_seconds: StrictFloat | StrictInt | None = Field(
        default=None,
        gt=0,
        le=600,
        allow_inf_nan=False,
    )

    @field_validator("base_branch")
    @classmethod
    def _validate_base_branch(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or cleaned.startswith("-") or ".." in cleaned or "\0" in cleaned:
            raise ValueError("Invalid base_branch name.")
        return _reject_executable_expression(cleaned, "base_branch")


class LimitsConfig(_StrictBaseModel):
    max_git_output_bytes: StrictInt = Field(default=DEFAULT_MAX_GIT_OUTPUT_BYTES, ge=1)
    max_changed_files: StrictInt = Field(default=DEFAULT_MAX_CHANGED_FILES, ge=1)
    max_diff_bytes: StrictInt = Field(default=DEFAULT_MAX_DIFF_BYTES, ge=1)
    max_diff_lines: StrictInt = Field(default=DEFAULT_MAX_DIFF_LINES, ge=1)
    max_report_bytes: StrictInt = Field(default=DEFAULT_MAX_REPORT_BYTES, ge=1)


class NotifierYamlConfig(_StrictBaseModel):
    version: StrictInt
    monitoring: PathMatchConfig | None = None
    rules: tuple[RuleConfig, ...] = ()
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    git: GitSettingsConfig = Field(default_factory=GitSettingsConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: int) -> int:
        if value not in SUPPORTED_SCHEMA_VERSIONS:
            supported = ", ".join(str(v) for v in sorted(SUPPORTED_SCHEMA_VERSIONS))
            raise ValueError(
                f"Unsupported configuration schema version {value}. Supported: {supported}."
            )
        return value

    @model_validator(mode="after")
    def _validate_cross_references(self) -> NotifierYamlConfig:
        seen_rules: set[str] = set()
        known_destinations = {dest.id for dest in self.notifications.destinations}
        for rule in self.rules:
            if rule.id in seen_rules:
                raise ValueError(f"Duplicate rule id: '{rule.id}'.")
            seen_rules.add(rule.id)
            for dest_id in rule.destinations:
                if dest_id not in known_destinations:
                    raise ValueError(
                        f"Rule '{rule.id}' references unknown destination '{dest_id}'."
                    )
        return self


_YAML_12_BOOL_PATTERN = re.compile(r"\A(?:true|True|TRUE|false|False|FALSE)\Z")


class _HardenedYamlLoader(yaml.SafeLoader):
    """SafeLoader subclass that rejects aliases, custom tags, duplicate keys, and YAML 1.1 bool quirks."""

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node:
        if self.check_event(yaml.AliasEvent):
            raise ConfigurationError("YAML aliases and anchors are not allowed in configuration.")
        return super().compose_node(parent, index)


_HardenedYamlLoader.yaml_implicit_resolvers = {
    first_char: [
        (tag, pattern)
        for tag, pattern in resolvers
        if tag != "tag:yaml.org,2002:bool"
    ]
    for first_char, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
for _bool_char in ("t", "T", "f", "F"):
    _HardenedYamlLoader.yaml_implicit_resolvers.setdefault(_bool_char, []).insert(
        0, ("tag:yaml.org,2002:bool", _YAML_12_BOOL_PATTERN)
    )


def _node_to_python(
    loader: _HardenedYamlLoader,
    node: yaml.Node,
    *,
    depth: int,
    node_budget: list[int],
    max_depth: int,
) -> Any:
    if depth > max_depth:
        raise ConfigurationError("Configuration nesting depth exceeded maximum limit.")
    node_budget[0] -= 1
    if node_budget[0] < 0:
        raise ConfigurationError("Configuration node count exceeded maximum limit.")

    if node.tag not in _ALLOWED_YAML_TAGS:
        raise ConfigurationError("Unsafe or unsupported YAML tag in configuration.")

    if isinstance(node, yaml.ScalarNode):
        return loader.construct_object(node, deep=False)

    if isinstance(node, yaml.SequenceNode):
        return [
            _node_to_python(
                loader,
                child,
                depth=depth + 1,
                node_budget=node_budget,
                max_depth=max_depth,
            )
            for child in node.value
        ]

    if isinstance(node, yaml.MappingNode):
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            if key_node.tag != "tag:yaml.org,2002:str":
                raise ConfigurationError("Configuration mapping keys must be strings.")
            key = _node_to_python(
                loader,
                key_node,
                depth=depth + 1,
                node_budget=node_budget,
                max_depth=max_depth,
            )
            if key in mapping:
                raise ConfigurationError(f"Duplicate YAML key '{key}' in configuration.")
            mapping[key] = _node_to_python(
                loader,
                value_node,
                depth=depth + 1,
                node_budget=node_budget,
                max_depth=max_depth,
            )
        return mapping

    raise ConfigurationError("Unsupported YAML structure in configuration.")


def safe_load_yaml_mapping(
    raw_content: str | bytes,
    *,
    max_bytes: int = MAX_CONFIG_FILE_BYTES,
    max_depth: int = MAX_YAML_DEPTH,
    max_nodes: int = MAX_YAML_NODES,
) -> dict[str, Any]:
    if isinstance(raw_content, bytes):
        raw_bytes = raw_content
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfigurationError("Configuration file must be valid UTF-8.") from exc
    else:
        text = raw_content
        raw_bytes = text.encode("utf-8")

    if len(raw_bytes) > max_bytes:
        raise ConfigurationError("Configuration file exceeds maximum allowed size.")

    loader = _HardenedYamlLoader(text)
    try:
        root = loader.get_single_node()
        if root is None:
            raise ConfigurationError("Configuration file is empty.")
        if not isinstance(root, yaml.MappingNode):
            raise ConfigurationError("Configuration root must be a YAML mapping.")
        budget = [max_nodes]
        parsed = _node_to_python(
            loader,
            root,
            depth=1,
            node_budget=budget,
            max_depth=max_depth,
        )
    except ConfigurationError:
        raise
    except yaml.YAMLError as exc:
        raise ConfigurationError("Invalid YAML syntax in configuration.") from exc
    finally:
        loader.dispose()

    if not isinstance(parsed, dict):
        raise ConfigurationError("Configuration root must be a YAML mapping.")
    return parsed


def parse_yaml_config(
    raw_content: str | bytes,
    *,
    max_bytes: int = MAX_CONFIG_FILE_BYTES,
    max_depth: int = MAX_YAML_DEPTH,
    max_nodes: int = MAX_YAML_NODES,
) -> NotifierYamlConfig:
    data = safe_load_yaml_mapping(
        raw_content,
        max_bytes=max_bytes,
        max_depth=max_depth,
        max_nodes=max_nodes,
    )
    try:
        return NotifierYamlConfig.model_validate(data)
    except ValidationError as exc:
        first_error = exc.errors()[0] if exc.errors() else None
        if first_error:
            loc = ".".join(str(part) for part in first_error.get("loc", ()))
            msg = first_error.get("msg", "validation failed")
            detail = f"Invalid configuration at '{loc}': {msg}" if loc else f"Invalid configuration: {msg}"
        else:
            detail = "Invalid configuration schema."
        raise ConfigurationError(detail) from exc


def load_yaml_config_file(
    path: str | Path,
    *,
    max_bytes: int = MAX_CONFIG_FILE_BYTES,
    max_depth: int = MAX_YAML_DEPTH,
    max_nodes: int = MAX_YAML_NODES,
) -> NotifierYamlConfig:
    config_path = Path(path)
    if not config_path.is_file():
        raise ConfigurationError("Configuration file was not found.")
    try:
        size = config_path.stat().st_size
    except OSError as exc:
        raise ConfigurationError("Unable to read configuration file.") from exc
    if size > max_bytes:
        raise ConfigurationError("Configuration file exceeds maximum allowed size.")
    try:
        raw_bytes = config_path.read_bytes()
    except OSError as exc:
        raise ConfigurationError("Unable to read configuration file.") from exc
    return parse_yaml_config(
        raw_bytes,
        max_bytes=max_bytes,
        max_depth=max_depth,
        max_nodes=max_nodes,
    )
