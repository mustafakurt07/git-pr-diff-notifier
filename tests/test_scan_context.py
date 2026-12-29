import subprocess
from dataclasses import FrozenInstanceError

import pytest

from pr_diff_notifier.core.git_client import (
    GitClient,
    GitMergeBaseError,
    GitRefNotFoundError,
    GitShallowCloneError,
)
from pr_diff_notifier.core.scan_context import ScanContext, list_changed_files
from tests.conftest import changed_contents, decode_html_body
from tests.test_notifier_main import _base_env, _run_main


def _commit_on(git_repo, branch, filename, content, message, name, email):
    git_repo.checkout(branch)
    git_repo.write(filename, content)
    sha = git_repo.commit_all(message, name, email)
    git_repo.fetch_origin()
    return sha


def _prepare_diverged_repo(git_repo):
    git_repo.write("app.toml", "base\n")
    git_repo.write("target.toml", "base\n")
    git_repo.commit_all("add files", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "base\npr\n")
    head_sha = git_repo.commit_all("pr change", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    _commit_on(
        git_repo,
        "development",
        "target.toml",
        "base\ntarget-only\n",
        "target only",
        "Base Author",
        "base@example.com",
    )
    git_repo.checkout("feature/xyz")
    return head_sha


def test_scan_context_is_immutable_and_resolves_shas_once(git_repo):
    git_repo.write("app.toml", "base\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "base\npr\n")
    head_sha = git_repo.commit_all("pr change", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    context = ScanContext.from_branch_scan(
        git_repo.path, "development", "feature/xyz", head_commit=head_sha
    )

    assert context.repository_path == str(git_repo.path)
    assert context.head_sha == head_sha
    assert context.base_sha == git_repo.run("rev-parse", "origin/development").stdout.strip()
    assert context.merge_base_sha == git_repo.run(
        "merge-base", context.base_sha, context.head_sha
    ).stdout.strip()
    with pytest.raises(FrozenInstanceError):
        context.head_sha = "changed"


def test_diverged_target_only_file_is_not_reported(git_repo, notifier):
    _prepare_diverged_repo(git_repo)

    changed = notifier.get_changed_files(["toml"], "development", "feature/xyz")
    changes = notifier.get_changed_lines(
        "app.toml", "origin/development", git_repo.head()
    )
    target_changes = notifier.get_changed_lines(
        "target.toml", "origin/development", git_repo.head()
    )

    assert changed == ["app.toml"]
    assert "target.toml" not in changed
    assert "pr" in changed_contents(changes)
    assert target_changes is None


def test_file_discovery_and_line_diff_share_merge_base_and_head(git_repo):
    head_sha = _prepare_diverged_repo(git_repo)
    context = ScanContext.from_branch_scan(
        git_repo.path, "development", "feature/xyz", head_commit=head_sha
    )

    files = list_changed_files(context, ["toml"])
    merge_base_diff = git_repo.run(
        "diff", "--name-only", f"{context.merge_base_sha}..{context.head_sha}"
    ).stdout.splitlines()
    two_dot_diff = git_repo.run(
        "diff", "--name-only", f"{context.base_sha}..{context.head_sha}"
    ).stdout.splitlines()

    assert files == ["app.toml"]
    assert "app.toml" in merge_base_diff
    assert "target.toml" not in merge_base_diff
    assert "target.toml" in two_dot_diff


def test_detached_head_scan_uses_build_source_version(git_repo, reload_notifier):
    git_repo.write("config.toml", "a = 1\n")
    git_repo.commit_all("add config", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("config.toml", "a = 1\nb = 2\n")
    commit = git_repo.commit_all("add b", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()
    git_repo.run("checkout", "--detach", commit)

    client = GitClient(cwd=git_repo.path)
    assert client.is_detached_head() is True

    notifier = reload_notifier(**_base_env(git_repo, commit))
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    assert exit_code == 0
    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "config.toml" in body
    assert "1 added, 0 deleted" in body
    assert "b = 2" not in body


def test_missing_base_ref_is_an_error_not_an_empty_diff(git_repo, reload_notifier, capsys):
    git_repo.write("config.toml", "a = 1\n")
    git_repo.commit_all("add config", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("config.toml", "a = 2\n")
    commit = git_repo.commit_all("edit config", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_TARGETBRANCH"] = "refs/heads/missing-base"
    notifier = reload_notifier(**env)
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    captured = capsys.readouterr()

    assert exit_code == 3
    assert "required Git reference was not found" in captured.out
    assert "No relevant file changes found." not in captured.out
    smtp.send_message.assert_not_called()

    with pytest.raises(GitRefNotFoundError):
        ScanContext.from_branch_scan(git_repo.path, "missing-base", "feature/xyz")


def test_empty_diff_is_not_treated_as_git_error(git_repo, notifier):
    git_repo.write("notes.txt", "hello\n")
    git_repo.commit_all("add notes", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("notes.txt", "hello\nworld\n")
    git_repo.commit_all("edit notes", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    context = ScanContext.from_branch_scan(
        git_repo.path, "development", "feature/xyz"
    )
    assert list_changed_files(context, ["toml"]) == []
    assert notifier.get_changed_files(["toml"], "development", "feature/xyz") == []


def test_shallow_clone_without_merge_base_raises_typed_error(git_repo, tmp_path):
    git_repo.write("app.toml", "one\n")
    git_repo.commit_all("first", "Base Author", "base@example.com")
    git_repo.write("app.toml", "one\ntwo\n")
    git_repo.commit_all("second", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "one\ntwo\nthree\n")
    git_repo.commit_all("feature", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    clone_path = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "--depth", "1", f"file://{git_repo.path}", str(clone_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    client = GitClient(cwd=clone_path)
    assert client.is_shallow_repository() is True

    with pytest.raises((GitShallowCloneError, GitRefNotFoundError, GitMergeBaseError)):
        ScanContext.from_branch_scan(clone_path, "development", "feature/xyz")


def test_main_reports_shallow_clone_explicitly(git_repo, tmp_path, reload_notifier, capsys):
    git_repo.write("config.toml", "a = 1\n")
    git_repo.commit_all("add config", "Base Author", "base@example.com")
    git_repo.write("config.toml", "a = 2\n")
    git_repo.commit_all("advance base", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("config.toml", "a = 2\nb = 3\n")
    commit = git_repo.commit_all("pr change", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    clone_path = tmp_path / "shallow-main"
    subprocess.run(
        ["git", "clone", "--depth", "1", "--branch", "feature/xyz", f"file://{git_repo.path}", str(clone_path)],
        check=True,
        capture_output=True,
        text=True,
    )

    env = _base_env(git_repo, commit)
    env["BUILD_REPOSITORY_LOCALPATH"] = str(clone_path)
    notifier = reload_notifier(**env)
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    captured = capsys.readouterr()

    assert exit_code == 3
    assert "Unable to scan:" in captured.out
    assert "No relevant file changes found." not in captured.out
    smtp.send_message.assert_not_called()


def test_unrelated_histories_raise_merge_base_error(git_repo, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-b", "development"], cwd=other, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "o@example.com"], cwd=other, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Other"], cwd=other, check=True, capture_output=True)
    (other / "other.toml").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=other, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "other"], cwd=other, check=True, capture_output=True)
    other_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=other, check=True, capture_output=True, text=True
    ).stdout.strip()

    git_repo.run("fetch", str(other), "HEAD")
    fetched = git_repo.run("rev-parse", "FETCH_HEAD").stdout.strip()
    assert fetched == other_sha

    with pytest.raises(GitMergeBaseError):
        ScanContext.resolve(git_repo.path, git_repo.head(), fetched)
