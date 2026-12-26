import os

from errors import ConfigurationError


SCAN_REQUIRED = (
    "BUILD_REPOSITORY_LOCALPATH",
    "BUILD_SOURCEVERSION",
)
NOTIFICATION_REQUIRED = (
    "SMTP_SERVER",
    "SMTP_PORT",
    "EMAIL_USER",
)


def _missing(keys):
    return [key for key in keys if not os.environ.get(key)]


def validate_scan_environment():
    missing = _missing(SCAN_REQUIRED)
    if missing:
        raise ConfigurationError("Missing required environment variables.")
    repo_dir = os.environ["BUILD_REPOSITORY_LOCALPATH"]
    if not os.path.isdir(repo_dir):
        raise ConfigurationError("Repository path is not available.")
    return repo_dir, os.environ["BUILD_SOURCEVERSION"]


def validate_notification_environment():
    missing = _missing(NOTIFICATION_REQUIRED)
    if missing:
        raise ConfigurationError("Missing required notification environment variables.")
    if not (os.environ.get("CONFIG_REVIEW_TEAM") or os.environ.get("TEAM_EMAIL")):
        raise ConfigurationError("Missing required notification environment variables.")
    try:
        port = int(os.environ["SMTP_PORT"])
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("SMTP port is invalid.") from exc
    if port <= 0 or port > 65535:
        raise ConfigurationError("SMTP port is invalid.")
    return port
