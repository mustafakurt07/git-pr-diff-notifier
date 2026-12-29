from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from pr_diff_notifier.cli import app
from pr_diff_notifier.core.attribution import BlameCache, parse_blame_porcelain
from pr_diff_notifier.core.config import CopyDetectionConfig, ScanConfig, ScanLimits
from pr_diff_notifier.core.errors import (
    EXIT_ANALYSIS,
    EXIT_CONFIGURATION,
    EXIT_SUCCESS,
    AnalysisError,
    AnalysisLimitError,
    ConfigurationError,
    RenderingError,
)
from pr_diff_notifier.core.git_client import (
    GitClient,
    GitClientError,
    GitOutputLimitError,
    GitTimeoutError,
)
from pr_diff_notifier.core.models import (
    FileChangeStatus,
    LineChange,
    PullRequestMetadata,
)
from pr_diff_notifier.core.scan_context import ScanContext
from pr_diff_notifier.core.service import analyze_changed_file, scan_pull_request
from pr_diff_notifier.reporters.html_report import render_html_report
from tests.conftest import GitRepo, NOTIFIER_ENV_KEYS, decode_html_body
from tests.test_notifier_main import _base_env

RUNNER = CliRunner()


def _set_env(monkeypatch, values):
    for key in NOTIFIER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        if value is not None:
            monkeypatch.setenv(key, str(value))


def _record_git_invocations(monkeypatch):
    commands: list[list[str]] = []
    original_run = GitClient._run

    def spy_run(self, args, *pargs, **kwargs):
        commands.append(list(args))
        return original_run(self, args, *pargs, **kwargs)

    monkeypatch.setattr(GitClient, "_run", spy_run)
    return commands


def test_parse_blame_porcelain_handles_repeated_commits_and_missing_authors():
    sha_a = "a" * 40
    sha_b = "b" * 40
    porcelain = (
        f"{sha_a} 1 1 2\n"
        "author Alice Öztürk\n"
        "filename app.toml\n"
        "\tline 1\n"
        f"{sha_a} 2 2\n"
        "\tauthor fake-in-source\n"
        f"{sha_b} 3 3 1\n"
        "author \n"
        "filename app.toml\n"
        "\tline 3\n"
    )

    parsed = parse_blame_porcelain(porcelain)

    assert parsed == {
        1: "Alice Öztürk",
        2: "Alice Öztürk",
        3: "Unknown",
    }
    assert parse_blame_porcelain("") == {}


def test_summary_mode_makes_zero_blame_and_zero_commit_log_subprocesses(
    git_repo, monkeypatch
):
    git_repo.write("app.toml", "a = 1\nb = 2\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/summary-fast")
    git_repo.write("app.toml", "a = 1\nb = 20\nc = 3\n")
    commit = git_repo.commit_all("edit app", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    commands = _record_git_invocations(monkeypatch)
    scan_config = ScanConfig(
        repository_path=str(git_repo.path),
        commit_hash=commit,
        base_branch="development",
        source_branch="feature/summary-fast",
        extensions=("toml",),
        detail_enabled=False,
    )
    metadata = PullRequestMetadata(
        title="Summary PR",
        base_branch="development",
        source_branch="feature/summary-fast",
    )

    outcome = scan_pull_request(scan_config, metadata)

    assert outcome.notification_required is True
    assert outcome.report is not None
    assert outcome.report.commit_message is None
    assert all(line.author is None for line in outcome.report.files[0].lines)
    assert not any(cmd and cmd[0] == "blame" for cmd in commands)
    assert not any(cmd and cmd[0] == "log" for cmd in commands)


def test_deleted_line_historical_attribution_uses_merge_base_and_accurate_html_label(
    git_repo, monkeypatch
):
    git_repo.write("notes.toml", "line1\n")
    git_repo.commit_all("line 1", "First Author", "first@example.com")
    git_repo.write("notes.toml", "line1\nline2\n")
    git_repo.commit_all("line 2", "Removed Line Author", "removed@example.com")
    git_repo.write("notes.toml", "line1\nline2\nline3\n")
    git_repo.commit_all("line 3", "Surviving Author", "surviving@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/delete-middle")
    git_repo.write("notes.toml", "line1\nline3\n")
    commit = git_repo.commit_all("delete line 2", "Deleter Author", "deleter@example.com")
    git_repo.fetch_origin()

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/delete-middle"
    env["PR_REPORT_DETAIL"] = "true"
    _set_env(monkeypatch, env)

    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        result = RUNNER.invoke(app, ["scan"])

    assert result.exit_code == EXIT_SUCCESS
    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "Line 2 Deleted (previously authored by Removed Line Author):" in body
    assert "Deleted by Removed Line Author" not in body
    assert "Surviving Author" not in body
    assert "Deleter Author" not in body


def test_attribution_ignores_dirty_working_tree_detached_head_and_other_branch_checkout(
    git_repo, monkeypatch
):
    git_repo.write("app.toml", "keep = 1\nold = 2\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/pinned")
    git_repo.write("app.toml", "keep = 1\nnew = 3\n")
    head_sha = git_repo.commit_all("pr edit", "PR Author", "pr@example.com")
    git_repo.fetch_origin()

    # Check out a totally different branch and dirty the working tree
    git_repo.checkout("development")
    git_repo.write("app.toml", "dirty = 999\noverwritten = true\n")

    context = ScanContext.from_branch_scan(
        git_repo.path, "development", "feature/pinned", head_commit=head_sha
    )
    change_on_other_branch = analyze_changed_file(context, "app.toml", include_authors=True)

    assert change_on_other_branch is not None
    deleted = [line for line in change_on_other_branch.lines if line.kind == "deleted"]
    added = [line for line in change_on_other_branch.lines if line.kind == "added"]
    assert deleted[0].author == "Base Author"
    assert added[0].author == "PR Author"

    # Now switch to detached HEAD at base commit while keeping working tree dirty
    git_repo.run("checkout", "--force", "--detach", context.base_sha)
    git_repo.write("app.toml", "detached-dirty = true\n")
    assert GitClient(cwd=git_repo.path).is_detached_head() is True

    change_on_detached = analyze_changed_file(context, "app.toml", include_authors=True)
    assert change_on_detached is not None
    assert [line.author for line in change_on_detached.lines] == ["Base Author", "PR Author"]


def test_deleted_renamed_and_copied_files_use_exact_commit_pinned_paths(
    git_repo, monkeypatch
):
    git_repo.write("gone.toml", "g1 = 1\ng2 = 2\n")
    git_repo.write("old_ren.toml", "r1 = 1\nr2 = 2\nr3 = 3\nr4 = 4\n")
    git_repo.write("pure_ren.toml", "p1 = 1\np2 = 2\n")
    git_repo.write("src_copy.toml", "c1 = 1\nc2 = 2\nc3 = 3\nc4 = 4\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/status-blame")
    git_repo.delete("gone.toml")
    git_repo.run("mv", "old_ren.toml", "new_ren.toml")
    git_repo.write("new_ren.toml", "r1 = 1\nr2 = 20\nr3 = 3\nr4 = 4\n")
    git_repo.run("mv", "pure_ren.toml", "pure_ren_v2.toml")
    git_repo.write("dst_copy.toml", "c1 = 1\nc2 = 2\nc3 = 3\nc4 = 40\n")
    commit = git_repo.commit_all("pr changes", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    commands = _record_git_invocations(monkeypatch)
    cache = BlameCache()
    scan_config = ScanConfig(
        repository_path=str(git_repo.path),
        commit_hash=commit,
        base_branch="development",
        source_branch="feature/status-blame",
        extensions=("toml",),
        detail_enabled=True,
    )
    metadata = PullRequestMetadata(
        title="Detailed status blame",
        base_branch="development",
        source_branch="feature/status-blame",
    )

    outcome = scan_pull_request(scan_config, metadata, blame_cache=cache)
    assert outcome.report is not None
    by_path = {item.path: item for item in outcome.report.files}

    # Deleted file: both deleted lines attributed via merge_base + old_path
    assert by_path["gone.toml"].status is FileChangeStatus.DELETED
    assert [line.author for line in by_path["gone.toml"].lines] == [
        "Base Author",
        "Base Author",
    ]

    # Renamed + edited file: deleted line from (merge_base, old_ren.toml), added from (head, new_ren.toml)
    assert by_path["new_ren.toml"].status is FileChangeStatus.RENAMED
    assert [(line.kind, line.author) for line in by_path["new_ren.toml"].lines] == [
        ("deleted", "Base Author"),
        ("added", "Feature Author"),
    ]

    # Copied + edited file: deleted line from (merge_base, src_copy.toml), added from (head, dst_copy.toml)
    assert by_path["dst_copy.toml"].status is FileChangeStatus.COPIED
    assert [(line.kind, line.author) for line in by_path["dst_copy.toml"].lines] == [
        ("deleted", "Base Author"),
        ("added", "Feature Author"),
    ]

    # Pure rename had zero hunks -> never blamed
    blame_commands = [cmd for cmd in commands if cmd and cmd[0] == "blame"]
    assert all("pure_ren" not in " ".join(cmd) for cmd in blame_commands)
    # Every blame command explicitly pinned a commit SHA (no working-tree blame)
    assert len(blame_commands) == 5  # gone@base, old_ren@base, new_ren@head, src_copy@base, dst_copy@head
    assert cache.cache_misses == 5
    assert cache.cache_hits >= 1  # gone.toml had 2 deleted lines served from 1 cached blame


def test_blame_cache_isolates_repository_commit_and_path(tmp_path):
    def make_repo(name: str, author_v1: str, author_v2: str):
        path = tmp_path / name
        path.mkdir()
        repo = GitRepo(path)
        repo.run("init", "-b", "development")
        repo.write("same.toml", "k = 1\n")
        repo.write("other.toml", "o = 1\n")
        sha1 = repo.commit_all("v1", author_v1, "v1@example.com")
        repo.write("same.toml", "k = 2\n")
        sha2 = repo.commit_all("v2", author_v2, "v2@example.com")
        return repo, sha1, sha2

    repo_a, a_sha1, a_sha2 = make_repo("repo_a", "RepoA V1", "RepoA V2")
    repo_b, b_sha1, b_sha2 = make_repo("repo_b", "RepoB V1", "RepoB V2")

    ctx_a = ScanContext(str(repo_a.path), a_sha1, a_sha2, a_sha1)
    ctx_b = ScanContext(str(repo_b.path), b_sha1, b_sha2, b_sha1)

    cache = BlameCache()
    assert cache.get_line_author(ctx_a, a_sha1, "same.toml", 1) == "RepoA V1"
    assert cache.get_line_author(ctx_a, a_sha2, "same.toml", 1) == "RepoA V2"
    assert cache.get_line_author(ctx_a, a_sha2, "other.toml", 1) == "RepoA V1"
    assert cache.get_line_author(ctx_b, b_sha1, "same.toml", 1) == "RepoB V1"
    assert cache.get_line_author(ctx_b, b_sha2, "same.toml", 1) == "RepoB V2"
    assert cache.cache_misses == 5

    # Repeated queries hit cache without invoking git again
    assert cache.get_line_author(ctx_a, a_sha2, "same.toml", 1) == "RepoA V2"
    assert cache.get_line_author(ctx_b, b_sha1, "same.toml", 1) == "RepoB V1"
    assert cache.cache_hits == 2
    assert cache.cache_misses == 5


def test_missing_attribution_graceful_while_blame_failures_are_not_masked(
    git_repo, monkeypatch
):
    git_repo.write("app.toml", "a = 1\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/blame-errors")
    git_repo.write("app.toml", "a = 2\n")
    commit = git_repo.commit_all("edit", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    context = ScanContext.from_branch_scan(
        git_repo.path, "development", "feature/blame-errors", head_commit=commit
    )
    cache = BlameCache()
    # Out-of-range line or missing path returns Unknown gracefully
    assert cache.get_line_author(context, context.head_sha, None, 1) == "Unknown"
    assert cache.get_line_author(context, context.head_sha, "app.toml", 0) == "Unknown"
    assert cache.get_line_author(context, context.head_sha, "app.toml", 999) == "Unknown"

    # Real Git timeout or failure during scan MUST propagate as AnalysisError
    def fail_blame(self, commit_sha, path):
        raise GitTimeoutError("Git command timed out")

    monkeypatch.setattr(GitClient, "blame_file_porcelain", fail_blame)
    scan_config = ScanConfig(
        repository_path=str(git_repo.path),
        commit_hash=commit,
        base_branch="development",
        source_branch="feature/blame-errors",
        extensions=("toml",),
        detail_enabled=True,
    )
    metadata = PullRequestMetadata(
        title="Blame failure",
        base_branch="development",
        source_branch="feature/blame-errors",
    )

    with pytest.raises(AnalysisError, match="timed out"):
        scan_pull_request(scan_config, metadata)


def test_configurable_copy_detection_modes_and_validation(git_repo, monkeypatch):
    git_repo.write("orig.toml", "a = 1\nb = 2\nc = 3\n")
    git_repo.commit_all("add orig", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/copy-modes")
    git_repo.write("copy.toml", "a = 1\nb = 2\nc = 3\n")
    commit = git_repo.commit_all("copy unmodified", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/copy-modes"
    _set_env(monkeypatch, env)

    smtp_default = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp_default):
        res_default = RUNNER.invoke(app, ["scan"])
    assert res_default.exit_code == EXIT_SUCCESS
    assert "orig.toml → copy.toml" in decode_html_body(smtp_default.send_message.call_args[0][0])

    smtp_off = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp_off):
        res_off = RUNNER.invoke(app, ["scan", "--copy-detection", "off"])
    assert res_off.exit_code == EXIT_SUCCESS
    body_off = decode_html_body(smtp_off.send_message.call_args[0][0])
    assert "<b>copy.toml</b> (added;" in body_off

    res_invalid = RUNNER.invoke(app, ["scan", "--copy-detection", "invalid-mode"])
    assert res_invalid.exit_code == EXIT_CONFIGURATION


def test_limits_fail_explicitly_without_silent_truncation(git_repo, monkeypatch):
    git_repo.write("one.toml", "a = 1\n")
    git_repo.write("two.toml", "b = 1\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/large")
    git_repo.write("one.toml", "".join(f"line_{i} = {i}\n" for i in range(40)))
    git_repo.write("two.toml", "b = 2\n")
    commit = git_repo.commit_all("big change", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    metadata = PullRequestMetadata(
        title="Limit test",
        base_branch="development",
        source_branch="feature/large",
    )

    # 1. max_changed_files limit
    with pytest.raises(AnalysisLimitError, match="changed file count"):
        scan_pull_request(
            ScanConfig(
                repository_path=str(git_repo.path),
                commit_hash=commit,
                base_branch="development",
                source_branch="feature/large",
                extensions=("toml",),
                limits=ScanLimits(max_changed_files=1),
            ),
            metadata,
        )

    # 2. max_diff_lines limit
    with pytest.raises(AnalysisLimitError, match="diff size"):
        scan_pull_request(
            ScanConfig(
                repository_path=str(git_repo.path),
                commit_hash=commit,
                base_branch="development",
                source_branch="feature/large",
                extensions=("toml",),
                limits=ScanLimits(max_diff_lines=10),
            ),
            metadata,
        )

    # 3. max_diff_bytes / Git output limit
    with pytest.raises(AnalysisLimitError, match="output exceeded"):
        scan_pull_request(
            ScanConfig(
                repository_path=str(git_repo.path),
                commit_hash=commit,
                base_branch="development",
                source_branch="feature/large",
                extensions=("toml",),
                limits=ScanLimits(max_diff_bytes=50),
            ),
            metadata,
        )

    # Direct GitClient output limit check
    client = GitClient(cwd=git_repo.path, max_output_bytes=32)
    with pytest.raises(GitOutputLimitError):
        client.diff_text(
            git_repo.run("rev-parse", "development").stdout.strip(),
            commit,
            "one.toml",
            unified=0,
        )

    # 4. max_report_bytes limit via CLI -> exit code 3 (never truncates HTML)
    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/large"
    env["PR_MAX_REPORT_BYTES"] = "50"
    _set_env(monkeypatch, env)
    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        res_report = RUNNER.invoke(app, ["scan"])
    assert res_report.exit_code == EXIT_ANALYSIS
    assert "Report size exceeded configured limit." in res_report.output
    smtp.send_message.assert_not_called()

    # 5. Invalid limit env var -> ConfigurationError / exit code 2
    with pytest.raises(ConfigurationError):
        ScanLimits.from_env({"PR_MAX_DIFF_LINES": "0"})
    with pytest.raises(ConfigurationError):
        CopyDetectionConfig.from_env({"PR_RENAME_THRESHOLD": "150"})


def test_batch_blame_dramatically_reduces_subprocesses_over_per_line_blame(
    git_repo, monkeypatch
):
    git_repo.write("alpha.toml", "".join(f"a_{i} = {i}\n" for i in range(30)))
    git_repo.write("beta.toml", "".join(f"b_{i} = {i}\n" for i in range(30)))
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/many-lines")
    git_repo.write("alpha.toml", "".join(f"a_{i} = {i + 100}\n" for i in range(30)))
    git_repo.write("beta.toml", "".join(f"b_{i} = {i + 100}\n" for i in range(30)))
    commit = git_repo.commit_all("update 60 lines", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    commands = _record_git_invocations(monkeypatch)
    cache = BlameCache()
    scan_config = ScanConfig(
        repository_path=str(git_repo.path),
        commit_hash=commit,
        base_branch="development",
        source_branch="feature/many-lines",
        extensions=("toml",),
        detail_enabled=True,
    )
    metadata = PullRequestMetadata(
        title="Batch blame benchmark test",
        base_branch="development",
        source_branch="feature/many-lines",
    )

    outcome = scan_pull_request(scan_config, metadata, blame_cache=cache)
    assert outcome.report is not None
    total_changed_lines = sum(len(f.lines) for f in outcome.report.files)
    assert total_changed_lines == 120  # 60 deleted + 60 added

    blame_calls = [cmd for cmd in commands if cmd and cmd[0] == "blame"]
    # Legacy per-line blame would execute 120 git blame subprocesses; batch blame executes 4 (2 files * 2 commits)
    assert len(blame_calls) == 4
    assert cache.cache_misses == 4
    assert cache.cache_hits == 116
