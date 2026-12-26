import html
import os
import re
from urllib.parse import quote, urlparse


REDACTED = "[REDACTED]"
DETAIL_TRUE_VALUES = {"1", "true", "yes", "on", "detailed"}
HOSTNAME_PATTERN = re.compile(r"\A[A-Za-z0-9.-]+\Z")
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
)


def escape_html(value):
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def redact_secrets(value):
    if value is None:
        return ""
    redacted = str(value)
    for pattern in SECRET_PATTERNS:
        redacted = pattern.sub(REDACTED, redacted)
    return redacted


def is_detailed_report(raw_value=None):
    if raw_value is None:
        raw_value = os.environ.get("PR_REPORT_DETAIL", "")
    return str(raw_value).strip().lower() in DETAIL_TRUE_VALUES


def sanitize_header_value(value):
    if value is None:
        return ""
    return str(value).replace("\r", " ").replace("\n", " ").strip()


def normalize_hostname(value):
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


def trusted_report_hosts(git_hostname=None, collection_uri=None):
    hosts = set()
    configured_host = normalize_hostname(
        git_hostname if git_hostname is not None else os.environ.get("GIT_HOSTNAME", "your-pr-system.com")
    )
    if configured_host:
        hosts.add(configured_host)
    collection = collection_uri if collection_uri is not None else os.environ.get("SYSTEM_COLLECTIONURI", "")
    collection_host = normalize_hostname(collection) if collection else None
    if collection_host:
        hosts.add(collection_host)
    return hosts


def build_pr_url(git_hostname, organization, project, repo_name, pr_id):
    host = normalize_hostname(git_hostname)
    if not host or not pr_id:
        return None
    path = "/".join(
        quote(str(part), safe="")
        for part in (organization, project, "_git", repo_name, "pullrequest", pr_id)
    )
    return "https://" + host + "/" + path


def validate_pr_url(url, trusted_hosts):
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
