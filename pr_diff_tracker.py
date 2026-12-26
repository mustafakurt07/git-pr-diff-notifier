import os
import sys
import smtplib

from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from diff_analysis import parse_unified_diff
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
from report_models import PullRequestReport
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
    except GitClientError:
        print("Git error: diff failed")
        return "Diff failed"
    except Exception:
        print("Unexpected error: operation failed")
        return "Error occurred"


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
    except GitClientError:
        print("Error: git operation failed")
        return []
    except Exception:
        print("Error: git operation failed")
        return []


def get_commit_messages(base_branch, current_branch):
    try:
        context = ScanContext.from_branch_scan(
            os.getcwd(), base_branch, current_branch
        )
        messages = scan_commit_messages(context)
        return messages[0] if messages else "No commit message found"
    except GitClientError:
        print("Failed to get commit messages: git operation failed")
        return "Error occurred"
    except Exception:
        print("Failed to get commit messages: git operation failed")
        return "Error occurred"


def send_email(subject, body):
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
        print("Email sent successfully!")
    except Exception:
        print("Failed to send email.")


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
        change = get_changed_lines_for_scan(
            context, file_path, include_authors=include_authors
        )
        if change and change.lines:
            file_changes.append(change)
    return file_changes


def main():
    extensions = (
        [ext.strip() for ext in sys.argv[1].split(',')] if len(sys.argv) >= 2
        else DEFAULT_EXTENSION.split(',')
    )

    base_branch = os.getenv('SYSTEM_PULLREQUEST_TARGETBRANCH', 'development').replace('refs/heads/', '')
    current_branch = os.getenv('SYSTEM_PULLREQUEST_SOURCEBRANCH', 'HEAD').replace('refs/heads/', '')
    commit_hash = os.getenv('BUILD_SOURCEVERSION')
    organization = os.getenv('SYSTEM_COLLECTIONURI', '').rstrip('/').split('/')[-1]
    project = os.getenv('SYSTEM_TEAMPROJECT', '')
    repo_name = os.getenv('BUILD_REPOSITORY_NAME', '')
    pr_id = os.getenv('SYSTEM_PULLREQUEST_PULLREQUESTID', '')
    pr_title = os.getenv('SYSTEM_PULLREQUEST_TITLE', current_branch)
    git_host_name = os.getenv("GIT_HOSTNAME", "your-pr-system.com")
    detail_enabled = is_detailed_report()

    if not commit_hash or not REPO_DIR:
        print("Missing required environment variables.")
        sys.exit(1)

    os.chdir(REPO_DIR)

    try:
        context = ScanContext.from_branch_scan(
            REPO_DIR,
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
        print(_scan_failure_message(error))
        sys.exit(1)

    if not changed_files:
        print("No relevant file changes found.")
        sys.exit(0)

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
    email_body = render_html_report(report, trusted_hosts)
    subject = render_subject(
        sanitize_header_value(base_branch),
        sanitize_header_value(pr_title),
    )

    if file_changes:
        send_email(subject, email_body)
    else:
        print("No changes in specified file types, no email sent.")


if __name__ == "__main__":
    main()
