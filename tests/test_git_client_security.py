import os
import stat
import subprocess
from pathlib import Path

import pytest

from pr_diff_notifier.core.errors import AnalysisError
from pr_diff_notifier.core.git_client import (
    GitClient,
    GitClientError,
    GitTimeoutError,
    read_timeout_seconds,
)
from tests.conftest import changed_contents


def _write_executable(path, content):
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _marker_script(path, marker, body="exit 0"):
    return _write_executable(
        path,
        "#!/bin/sh\n"
        f"echo ran > '{marker}'\n"
        f"{body}\n",
    )


def test_source_tree_has_no_shell_execution():
    root = Path(__file__).resolve().parents[1]
    source_files = [root / "pr_diff_tracker.py", *(root / "src" / "pr_diff_notifier").rglob("*.py")]
    assert len(source_files) > 2
    for file_path in source_files:
        source = file_path.read_text(encoding="utf-8")
        assert "shell=True" not in source
        assert "os.system" not in source
        assert " | grep " not in source


def test_resolve_commit_returns_immutable_sha(git_repo):
    client = GitClient(cwd=git_repo.path)
    sha = client.resolve_commit("HEAD")

    assert sha == git_repo.head()
    assert len(sha) in (40, 64)


def test_invalid_and_option_like_refs_are_rejected(git_repo):
    client = GitClient(cwd=git_repo.path)

    for ref in ("not-a-commit", "--output=evil", "-n", "HEAD^{tree}", ""):
        with pytest.raises(GitClientError):
            client.resolve_commit(ref)


def test_malicious_ref_does_not_execute_injected_command(git_repo, tmp_path, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")
    marker = tmp_path / "injected_from_ref"

    with pytest.raises(AnalysisError):
        notifier.get_changed_lines(
            "app.toml",
            f"HEAD; touch {marker}",
            "HEAD",
        )
    assert not marker.exists()


def test_malicious_branch_name_does_not_execute_injected_command(git_repo, tmp_path, notifier):
    marker = tmp_path / "injected_from_branch"

    with pytest.raises(AnalysisError):
        notifier.get_changed_files(
            ["toml"],
            f"development; touch {marker}",
            "feature/xyz",
        )
    assert not marker.exists()
    with pytest.raises(AnalysisError):
        notifier.get_commit_messages(
            f"development$(touch {marker})",
            "feature/xyz",
        )
    assert not marker.exists()


def test_filename_with_shell_metacharacters_is_handled_literally(git_repo, notifier):
    marker = git_repo.path / "injected_from_filename"
    filename = "weird\"; touch injected_from_filename; echo \".toml"
    git_repo.write(filename, "name = \"demo\"\n")
    git_repo.commit_all("add weird file", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.write(filename, "name = \"changed\"\n")
    commit = git_repo.commit_all("edit weird file", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    changed = notifier.get_changed_files(["toml"], "development", "feature/xyz")
    changes = notifier.get_changed_lines(filename, "development", commit)

    assert filename in changed
    assert "name = \"changed\"" in changed_contents(changes)
    assert notifier.get_author(filename, 1) == "Feature Author"
    assert not marker.exists()


def test_filename_with_command_substitution_is_handled_literally(git_repo, notifier):
    filename = "$(touch pwned_subshell).toml"
    git_repo.write(filename, "value = 1\n")
    git_repo.commit_all("add subshell name", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.write(filename, "value = 2\n")
    commit = git_repo.commit_all("edit subshell name", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    changed = notifier.get_changed_files(["toml"], "development", "feature/xyz")
    changes = notifier.get_changed_lines(filename, "origin/development", commit)

    assert filename in changed
    assert "value = 2" in changed_contents(changes)
    assert not (git_repo.path / "pwned_subshell").exists()


def test_filename_with_spaces_quotes_and_leading_dash(git_repo, notifier):
    spaced = "file with spaces.toml"
    dashed = "-dash.toml"
    git_repo.write(spaced, "a = 1\n")
    (git_repo.path / dashed).write_text("b = 1\n", encoding="utf-8")
    git_repo.commit_all("add special names", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.write(spaced, "a = 2\n")
    (git_repo.path / dashed).write_text("b = 2\n", encoding="utf-8")
    commit = git_repo.commit_all("edit special names", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    changed = notifier.get_changed_files(["toml"], "development", "feature/xyz")

    assert spaced in changed
    assert dashed in changed
    assert "a = 2" in changed_contents(notifier.get_changed_lines(spaced, "development", commit))
    assert "b = 2" in changed_contents(notifier.get_changed_lines(dashed, "development", commit))
    assert notifier.get_author(spaced, 1) == "Feature Author"
    assert notifier.get_author(dashed, 1) == "Feature Author"


def test_glob_metacharacters_in_filename_are_literal(git_repo, notifier):
    literal_name = "star*.toml"
    other_name = "starX.toml"
    git_repo.write(literal_name, "star = 1\n")
    git_repo.write(other_name, "other = 1\n")
    git_repo.commit_all("add glob-like names", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.write(literal_name, "star = 2\n")
    commit = git_repo.commit_all("edit literal star file", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    changed = notifier.get_changed_files(["toml"], "development", "feature/xyz")
    changes = notifier.get_changed_lines(literal_name, "development", commit)

    assert literal_name in changed
    assert other_name not in changed
    assert "star = 2" in changed_contents(changes)
    assert "other = 1" not in changed_contents(changes)
    assert notifier.get_author(literal_name, 1) == "Feature Author"


def test_external_diff_and_textconv_are_not_executed(git_repo, tmp_path, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"changed\"\n")
    commit = git_repo.commit_all("edit toml", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    diff_marker = tmp_path / "external_diff_ran"
    textconv_marker = tmp_path / "textconv_ran"
    diff_script = _marker_script(tmp_path / "evil-diff.sh", diff_marker)
    textconv_script = _write_executable(
        tmp_path / "evil-textconv.sh",
        "#!/bin/sh\n"
        f"echo ran > '{textconv_marker}'\n"
        "cat \"$1\"\n",
    )

    git_repo.write(".gitattributes", "app.toml diff=evil\n")
    git_repo.run("add", ".gitattributes")
    git_repo.run("commit", "-m", "attributes")
    git_repo.run("config", "diff.external", str(diff_script))
    git_repo.run("config", "diff.evil.textconv", str(textconv_script))
    os.environ["GIT_EXTERNAL_DIFF"] = str(diff_script)

    try:
        changed = notifier.get_changed_files(["toml"], "development", "feature/xyz")
        changes = notifier.get_changed_lines("app.toml", "development", commit)
        author = notifier.get_author("app.toml", 1)
    finally:
        os.environ.pop("GIT_EXTERNAL_DIFF", None)

    assert "app.toml" in changed
    assert "name = \"changed\"" in changed_contents(changes)
    assert author == "Feature Author"
    assert not diff_marker.exists()
    assert not textconv_marker.exists()


def test_git_client_timeout_raises_timeout_error(git_repo, tmp_path):
    sleeper = _write_executable(tmp_path / "slow-git", "#!/bin/sh\nsleep 5\n")
    client = GitClient(cwd=git_repo.path, timeout=0.2, git_bin=str(sleeper))

    with pytest.raises(GitTimeoutError):
        client.resolve_commit("HEAD")


def test_public_functions_handle_timeout_without_hanging(git_repo, notifier, monkeypatch):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    def raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0] if args else "git", timeout=0.1)

    monkeypatch.setattr("pr_diff_notifier.core.git_client.subprocess.Popen", raise_timeout)

    with pytest.raises(AnalysisError):
        notifier.get_changed_lines("app.toml", "HEAD", "HEAD")
    assert notifier.get_author("app.toml", 1) == "Unknown"
    with pytest.raises(AnalysisError):
        notifier.get_changed_files(["toml"], "development", "feature/xyz")
    with pytest.raises(AnalysisError):
        notifier.get_commit_messages("development", "feature/xyz")


def test_timeout_configuration_reads_environment(monkeypatch):
    monkeypatch.setenv("GIT_COMMAND_TIMEOUT", "7.5")
    assert read_timeout_seconds() == 7.5

    monkeypatch.setenv("GIT_COMMAND_TIMEOUT", "invalid")
    assert read_timeout_seconds() == 30.0

    monkeypatch.setenv("GIT_COMMAND_TIMEOUT", "0")
    assert read_timeout_seconds() == 30.0


def test_git_errors_do_not_print_command_output(git_repo, notifier, capsys):
    with pytest.raises(AnalysisError):
        notifier.get_changed_lines("app.toml", "not-a-commit", "HEAD")
    captured = capsys.readouterr()

    assert "fatal:" not in captured.out
    assert "not-a-commit" not in captured.out
    assert "ambiguous argument" not in captured.out
