import os
import sys
import smtplib
import re

from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from git_client import GitClient, GitClientError

# Configuration (Replace with your SMTP and team emails)
SMTP_SERVER = os.environ.get("SMTP_SERVER")
SMTP_PORT = os.environ.get("SMTP_PORT")
EMAIL_USER = os.environ.get("EMAIL_USER")
TEAM_EMAIL = os.environ.get("TEAM_EMAIL")

REPO_DIR = os.getenv('BUILD_REPOSITORY_LOCALPATH')
DEFAULT_EXTENSION = "toml,kts,gradle,pro"
CONFIGURATION_TEAM = os.getenv("CONFIG_REVIEW_TEAM", TEAM_EMAIL)


def get_changed_lines(file_path, base_commit, target_commit):
    try:
        client = GitClient()
        base_sha = client.resolve_commit(base_commit)
        target_sha = client.resolve_commit(target_commit)
        diff = client.diff_text(base_sha, target_sha, file_path, three_dot=False, unified=0)

        if not diff.strip():
            return None

        changed_lines = []
        old_line_num = 0
        new_line_num = 0

        for line in diff.split('\n'):
            if line.startswith('@@'):
                match = re.search(r'@@ \-(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@', line)
                if match:
                    old_line_num = int(match.group(1))
                    new_line_num = int(match.group(2))
                continue
            if line.startswith('--- ') or line.startswith('+++ '):
                continue

            author = get_author(file_path, new_line_num)

            if line.startswith('-'):
                changed_lines.append(
                    f'<span style="color: red;">🔴 Line {old_line_num} Deleted by {author}:</span> '
                    f'<span style="color: black;">{line[1:]}</span>'
                )
                old_line_num += 1
            elif line.startswith('+'):
                changed_lines.append(
                    f'<span style="color: green;">🟢 Line {new_line_num} Added by {author}:</span> '
                    f'<span style="color: black;">{line[1:]}</span>'
                )
                new_line_num += 1
            elif line.startswith(' '):
                old_line_num += 1
                new_line_num += 1

        return '<br>'.join(changed_lines) if changed_lines else ""

    except GitClientError:
        print(f"Git error ({file_path}): diff failed")
        return "Diff failed"
    except Exception:
        print(f"Unexpected error ({file_path}): operation failed")
        return "Error occurred"


def get_author(file_path, line_number):
    try:
        return GitClient().blame_author(file_path, line_number)
    except GitClientError:
        return "Unknown"


def get_changed_files(extensions, base_branch, current_branch):
    try:
        client = GitClient()
        base_sha = client.resolve_origin_branch(base_branch)
        current_sha = client.resolve_origin_branch(current_branch)
        files = client.diff_name_only(
            base_sha, current_sha, diff_filter="MARC", three_dot=True
        )

        valid_files = []
        for f in files:
            if any(f.endswith(ext) for ext in extensions) or "build-logic" in f:
                diff_output = client.diff_text(
                    base_sha, current_sha, f, three_dot=True
                ).strip()

                is_same = client.diff_is_quiet(
                    base_sha, current_sha, f, three_dot=False
                )

                if diff_output and not is_same:
                    valid_files.append(f)

        return valid_files
    except GitClientError:
        print("Error: git operation failed")
        return []
    except Exception:
        print("Error: git operation failed")
        return []


def get_commit_messages(base_branch, current_branch):
    try:
        client = GitClient()
        base_sha = client.resolve_origin_branch(base_branch)
        current_sha = client.resolve_origin_branch(current_branch)
        messages = client.log_subjects(base_sha, current_sha)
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
    msg['Subject'] = subject
    msg['Cc'] = TEAM_EMAIL

    msg.attach(MIMEText(body, 'html'))

    try:
        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
        server.starttls()
        server.send_message(msg)
        server.quit()
        print("Email sent successfully!")
    except Exception as e:
        print(f"Failed to send email: {str(e)}")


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

    if not commit_hash or not REPO_DIR:
        print("Missing required environment variables.")
        sys.exit(1)

    os.chdir(REPO_DIR)

    changed_files = get_changed_files(extensions, base_branch, current_branch)
    if not changed_files:
        print("No relevant file changes found.")
        sys.exit(0)

    commit_message = get_commit_messages(base_branch, current_branch)
    pr_link = f"https://{git_host_name}/{organization}/{project}/_git/{repo_name}/pullrequest/{pr_id}" if pr_id else "PR link not found"

    email_body = f"""
    <html><body>
    <p><b>Pull Request Detected</b></p>
    <p><b>Title:</b> {pr_title}</p>
    <p><b>Base Branch:</b> {base_branch}</p>
    <p><b>Commit Message:</b> {commit_message}</p>
    <p><b>Link:</b> <a href="{pr_link}">{pr_link}</a></p>
    <hr>
    <b>Changed Files:</b><ul>
    """

    has_changes = False
    for file in changed_files:
        changes = get_changed_lines(file, f'origin/{base_branch}', commit_hash)
        if changes:
            email_body += f"<li><b>{file}</b><br>{changes}</li>"
            has_changes = True

    email_body += "</ul><p>Best regards,<br>Your CI Bot</p></body></html>"

    if has_changes:
        send_email(f"[PR] {base_branch} - Changes in {pr_title}", email_body)
    else:
        print("No changes in specified file types, no email sent.")


if __name__ == "__main__":
    main()
