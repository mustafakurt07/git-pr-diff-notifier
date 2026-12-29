import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for candidate in (SRC, ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))


NOTIFIER_ENV_KEYS = (
    "SMTP_SERVER",
    "SMTP_PORT",
    "EMAIL_USER",
    "TEAM_EMAIL",
    "CONFIG_REVIEW_TEAM",
    "BUILD_REPOSITORY_LOCALPATH",
    "BUILD_SOURCEVERSION",
    "SYSTEM_PULLREQUEST_TARGETBRANCH",
    "SYSTEM_PULLREQUEST_SOURCEBRANCH",
    "SYSTEM_PULLREQUEST_PULLREQUESTID",
    "SYSTEM_PULLREQUEST_TITLE",
    "SYSTEM_COLLECTIONURI",
    "SYSTEM_TEAMPROJECT",
    "BUILD_REPOSITORY_NAME",
    "GIT_HOSTNAME",
    "PR_REPORT_DETAIL",
    "GIT_COMMAND_TIMEOUT",
    "GIT_MAX_OUTPUT_BYTES",
    "PR_COPY_DETECTION",
    "PR_RENAME_THRESHOLD",
    "PR_COPY_THRESHOLD",
    "PR_MAX_CHANGED_FILES",
    "PR_MAX_DIFF_BYTES",
    "PR_MAX_DIFF_LINES",
    "PR_MAX_REPORT_BYTES",
)


def changed_contents(change):
    if change is None:
        return ""
    if isinstance(change, str):
        return change
    return "\n".join(line.content for line in change.lines)


def run_git(repo, *args, check=True):
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=check,
        capture_output=True,
        text=True,
    )


class GitRepo:
    def __init__(self, path):
        self.path = Path(path)

    def run(self, *args, check=True):
        return run_git(self.path, *args, check=check)

    def write(self, relative, content):
        file_path = self.path / relative
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
        return file_path

    def delete(self, relative):
        (self.path / relative).unlink()

    def commit_all(self, message, name, email):
        self.run("config", "user.name", name)
        self.run("config", "user.email", email)
        self.run("add", "-A")
        self.run("commit", "-m", message)
        return self.head()

    def checkout(self, branch, create=False):
        if create:
            self.run("checkout", "-b", branch)
        else:
            self.run("checkout", branch)

    def fetch_origin(self):
        self.run("fetch", "origin")

    def head(self):
        return self.run("rev-parse", "HEAD").stdout.strip()

    def start_branch(self, branch):
        self.checkout(branch, create=True)
        self.fetch_origin()


@pytest.fixture(autouse=True)
def restore_cwd():
    original = os.getcwd()
    yield
    os.chdir(original)


@pytest.fixture
def git_repo(tmp_path, monkeypatch):
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo = GitRepo(repo_path)
    repo.run("init", "-b", "development")
    repo.write("README.md", "init\n")
    repo.commit_all("initial", "Base Author", "base@example.com")
    repo.run("remote", "add", "origin", str(repo_path))
    repo.fetch_origin()
    monkeypatch.chdir(repo_path)
    return repo


@pytest.fixture
def notifier():
    import pr_diff_tracker

    return pr_diff_tracker


@pytest.fixture
def reload_notifier(monkeypatch):
    def _reload(**env):
        for key in NOTIFIER_ENV_KEYS:
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, str(value))
        import pr_diff_tracker

        return importlib.reload(pr_diff_tracker)

    return _reload


def decode_html_body(message):
    payload = message.get_payload()[0]
    charset = payload.get_content_charset() or "utf-8"
    raw = payload.get_payload(decode=True)
    if raw is None:
        return payload.get_payload()
    return raw.decode(charset)
