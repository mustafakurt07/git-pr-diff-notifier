from __future__ import annotations

import html
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from urllib.parse import quote, urlparse

REDACTED = "[REDACTED]"
DETAIL_TRUE_VALUES = frozenset({"1", "true", "yes", "on", "detailed"})
HOSTNAME_PATTERN = re.compile(r"\A[A-Za-z0-9.-]+\Z")
PEM_PRIVATE_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
PEM_PRIVATE_KEY_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")
SECRET_PATTERNS = (
    re.compile(
        r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
        r"client[_-]?secret|private[_-]?key)\b\s*[:=]\s*['\"]?[^\s'\"]+"
    ),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*"),
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
        re.DOTALL,
    ),
    PEM_PRIVATE_KEY_BEGIN,
    PEM_PRIVATE_KEY_END,
)


def escape_html(value: object) -> str:
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def redact_secrets(value: object) -> str:
    if value is None:
        return ""
    redacted = str(value)
    for pattern in SECRET_PATTERNS:
        redacted = pattern.sub(REDACTED, redacted)
    return redacted


def redact_multiline_lines(entries: Sequence[tuple[str, str]]) -> list[str]:
    """Redact secrets across consecutive diff lines, including multiline PEM private keys."""
    in_private_key: dict[str, bool] = {}
    redacted_lines: list[str] = []

    for kind, content in entries:
        text = "" if content is None else str(content)
        has_begin = bool(PEM_PRIVATE_KEY_BEGIN.search(text))
        has_end = bool(PEM_PRIVATE_KEY_END.search(text))

        if has_begin and has_end:
            in_private_key[kind] = False
            redacted_lines.append(redact_secrets(text))
        elif has_begin:
            in_private_key[kind] = True
            redacted_lines.append(REDACTED)
        elif in_private_key.get(kind, False):
            if has_end:
                in_private_key[kind] = False
            redacted_lines.append(REDACTED)
        else:
            redacted_lines.append(redact_secrets(text))

    return redacted_lines


def is_detailed_report(
    raw_value: object = None,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    if raw_value is None:
        source_env = os.environ if env is None else env
        raw_value = source_env.get("PR_REPORT_DETAIL", "")
    return str(raw_value).strip().lower() in DETAIL_TRUE_VALUES


def sanitize_header_value(value: object) -> str:
    if value is None:
        return ""
    return str(value).replace("\r", " ").replace("\n", " ").strip()


def normalize_hostname(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if "://" in text:
        parsed = urlparse(text)
        host = parsed.hostname
    else:
        if any(char in text for char in "/\\:@ \t\r\n"):
            return None
        host = text
    if not host or not HOSTNAME_PATTERN.fullmatch(host):
        return None
    return host.lower()


def trusted_report_hosts(
    git_hostname: str | None = None,
    collection_uri: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> set[str]:
    source_env = os.environ if env is None else env
    hosts: set[str] = set()
    configured_host = normalize_hostname(
        git_hostname
        if git_hostname is not None
        else source_env.get("GIT_HOSTNAME", "your-pr-system.com")
    )
    if configured_host:
        hosts.add(configured_host)
    collection = (
        collection_uri
        if collection_uri is not None
        else source_env.get("SYSTEM_COLLECTIONURI", "")
    )
    collection_host = normalize_hostname(collection) if collection else None
    if collection_host:
        hosts.add(collection_host)
    return hosts


def build_pr_url(
    git_hostname: str | None,
    organization: str,
    project: str,
    repo_name: str,
    pr_id: str,
) -> str | None:
    host = normalize_hostname(git_hostname)
    if not host or not pr_id:
        return None
    path = "/".join(
        quote(str(part), safe="")
        for part in (organization, project, "_git", repo_name, "pullrequest", pr_id)
    )
    return "https://" + host + "/" + path


def validate_pr_url(
    url: str | None,
    trusted_hosts: Iterable[str],
) -> str | None:
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return None
    if parsed.username or parsed.password:
        return None
    host = parsed.hostname.lower() if parsed.hostname else None
    if not host or host not in {item.lower() for item in trusted_hosts}:
        return None
    if parsed.port not in (None, 80, 443):
        return None
    return url
