import os
import sys
import smtplib

from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from diff_analysis import parse_unified_diff
from errors import (
    AnalysisError,
    NotifierError,
    NotificationError,
    RenderingError,
)
from git_client import (
    GitClient,
    GitClientError,
    GitMergeBaseError,
    GitRefNotFoundError,
    GitShallowCloneError,
)
from html_report import render_html_report, render_subject
from privacy import (
    build_pr_url,
    is_detailed_report,
    sanitize_header_value,
    trusted_report_hosts,
    validate_pr_url,
)
from report_models import DeliveryResult, PullRequestReport
from runtime_config import validate_notification_environment, validate_scan_environment
from sanitized_log import log_error, log_info
from scan_context import (
    ScanContext,
    diff_file_against_scan,
    list_changed_files,
    scan_commit_messages,
)

# Configuration (Replace with your SMTP and team emails)
SMTP_SERVER = os.environ.get("SMTP_SERVER")
SMTP_PORT = os.environ.get("SMTP_PORT")
EMAIL_USER = os.environ.get("EMAIL_USER")
TEAM_EMAIL = os.environ.get("TEAM_EMAIL")

REPO_DIR = os.getenv('BUILD_REPOSITORY_LOCALPATH')
DEFAULT_EXTENSION = "toml,kts,gradle,pro"
CONFIGURATION_TEAM = os.getenv("CONFIG_REVIEW_TEAM", TEAM_EMAIL)


def analyze_changed_file(context, file_path, include_authors=True):
    diff = diff_file_against_scan(context, file_path)
    author_lookup = get_author if include_authors else None
    return parse_unified_diff(file_path, diff, author_lookup)


def get_changed_lines_for_scan(context, file_path, include_authors=True):
    return analyze_changed_file(context, file_path, include_authors=include_authors)


def get_changed_lines(file_path, base_commit, target_commit):
    try:
        context = ScanContext.resolve(os.getcwd(), base_commit, target_commit)
        return get_changed_lines_for_scan(context, file_path, include_authors=True)
    except GitClientError as error:
        log_error("Git error: diff failed")
        raise AnalysisError("Diff failed") from error
    except AnalysisError:
        raise
    except Exception as error:
        log_error("Unexpected error: operation failed")
        raise AnalysisError("Error occurred") from error


def get_author(file_path, line_number):
    try:
        return GitClient().blame_author(file_path, line_number)
    except GitClientError:
        return "Unknown"


def get_changed_files(extensions, base_branch, current_branch):
    try:
        context = ScanContext.from_branch_scan(
            os.getcwd(), base_branch, current_branch
        )
        return list_changed_files(context, extensions)
    except GitClientError as error:
        log_error("Error: git operation failed")
        raise AnalysisError("Git operation failed") from error
    except Exception as error:
        log_error("Error: git operation failed")
        raise AnalysisError("Git operation failed") from error


def get_commit_messages(base_branch, current_branch):
    try:
        context = ScanContext.from_branch_scan(
            os.getcwd(), base_branch, current_branch
        )
        messages = scan_commit_messages(context)
        return messages[0] if messages else "No commit message found"
    except GitClientError as error:
        log_error("Failed to get commit messages: git operation failed")
        raise AnalysisError("Error occurred") from error
    except Exception as error:
        log_error("Failed to get commit messages: git operation failed")
        raise AnalysisError("Error occurred") from error


def send_email(subject, body):
    validate_notification_environment()

    msg = MIMEMultipart()
    msg['From'] = EMAIL_USER
    msg['To'] = CONFIGURATION_TEAM
    msg['Subject'] = sanitize_header_value(subject)
    msg['Cc'] = TEAM_EMAIL

    msg.attach(MIMEText(body, 'html'))

    try:
        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
        server.starttls()
        server.send_message(msg)
        server.quit()
        log_info("Email sent successfully!")
        return DeliveryResult(True, "Email sent successfully!")
    except Exception:
        log_error("Failed to send email.")
        return DeliveryResult(False, "Failed to send email.")


def _scan_failure_message(error):
    if isinstance(error, GitShallowCloneError):
        return "Unable to scan: shallow clone does not contain merge base."
    if isinstance(error, GitRefNotFoundError):
        return "Unable to scan: required Git reference was not found."
    if isinstance(error, GitMergeBaseError):
        return "Unable to scan: merge base could not be resolved."
    return "Unable to scan: git operation failed."


def _collect_file_changes(context, changed_files, include_authors):
    file_changes = []
    for file_path in changed_files:
        try:
            change = get_changed_lines_for_scan(
                context, file_path, include_authors=include_authors
            )
        except GitClientError as error:
            raise AnalysisError("Diff failed") from error
        if change and change.lines:
            file_changes.append(change)
    return file_changes


def _run_scan():
    extensions = (
        [ext.strip() for ext in sys.argv[1].split(',')] if len(sys.argv) >= 2
        else DEFAULT_EXTENSION.split(',')
    )

    repo_dir, commit_hash = validate_scan_environment()
    base_branch = os.getenv('SYSTEM_PULLREQUEST_TARGETBRANCH', 'development').replace('refs/heads/', '')
    current_branch = os.getenv('SYSTEM_PULLREQUEST_SOURCEBRANCH', 'HEAD').replace('refs/heads/', '')
    organization = os.getenv('SYSTEM_COLLECTIONURI', '').rstrip('/').split('/')[-1]
    project = os.getenv('SYSTEM_TEAMPROJECT', '')
    repo_name = os.getenv('BUILD_REPOSITORY_NAME', '')
    pr_id = os.getenv('SYSTEM_PULLREQUEST_PULLREQUESTID', '')
    pr_title = os.getenv('SYSTEM_PULLREQUEST_TITLE', current_branch)
    git_host_name = os.getenv("GIT_HOSTNAME", "your-pr-system.com")
    detail_enabled = is_detailed_report()

    os.chdir(repo_dir)

    try:
        context = ScanContext.from_branch_scan(
            repo_dir,
            base_branch,
            current_branch,
            head_commit=commit_hash,
        )
        changed_files = list_changed_files(context, extensions)
        messages = scan_commit_messages(context)
        commit_message = messages[0] if messages else "No commit message found"
        file_changes = _collect_file_changes(
            context, changed_files, include_authors=detail_enabled
        )
    except GitClientError as error:
        raise AnalysisError(_scan_failure_message(error)) from error

    if not changed_files:
        log_info("No relevant file changes found.")
        return

    trusted_hosts = trusted_report_hosts(
        git_hostname=git_host_name,
        collection_uri=os.getenv("SYSTEM_COLLECTIONURI", ""),
    )
    pr_link = None
    if pr_id:
        pr_link = validate_pr_url(
            build_pr_url(git_host_name, organization, project, repo_name, pr_id),
            trusted_hosts,
        )

    report = PullRequestReport(
        title=pr_title,
        base_branch=base_branch,
        pr_url=pr_link,
        files=tuple(file_changes),
        detail_enabled=detail_enabled,
        commit_message=commit_message if detail_enabled else None,
    )
    try:
        email_body = render_html_report(report, trusted_hosts)
        subject = render_subject(
            sanitize_header_value(base_branch),
            sanitize_header_value(pr_title),
        )
    except RenderingError:
        raise
    except Exception as error:
        raise RenderingError("Report rendering failed.") from error

    if not file_changes:
        log_info("No changes in specified file types, no email sent.")
        return

    result = send_email(subject, email_body)
    if not result.delivered:
        raise NotificationError(result.message)


def main():
    try:
        _run_scan()
    except NotifierError as error:
        log_error(error.public_message)
        sys.exit(error.exit_code)
    except Exception:
        log_error("Unexpected error.")
        sys.exit(3)


if __name__ == "__main__":
    main()
