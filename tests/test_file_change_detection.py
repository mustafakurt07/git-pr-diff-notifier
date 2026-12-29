from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from pr_diff_notifier.cli import app
from pr_diff_notifier.core.config import ScanConfig
from pr_diff_notifier.core.errors import EXIT_SUCCESS
from pr_diff_notifier.core.git_client import (
    GitClient,
    GitClientError,
    parse_name_status_z,
)
from pr_diff_notifier.core.models import (
    ChangedFileEntry,
    FileChange,
    FileChangeStatus,
    PullRequestMetadata,
    PullRequestReport,
)
from pr_diff_notifier.core.scan_context import (
    ScanContext,
    discover_changed_files,
    matches_monitored_path,
    matches_monitoring_rules,
    normalize_extensions,
)
from pr_diff_notifier.core.service import analyze_changed_file, scan_pull_request
from pr_diff_notifier.reporters.html_report import render_html_report
from tests.conftest import NOTIFIER_ENV_KEYS, decode_html_body
from tests.test_notifier_main import _base_env, _run_main

RUNNER = CliRunner()


def _set_env(monkeypatch, values):
    for key in NOTIFIER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        if value is not None:
            monkeypatch.setenv(key, str(value))


def test_parse_name_status_z_parses_all_supported_statuses_and_special_filenames():
    raw = (
        "A\0added.toml\0"
        "M\0modified.toml\0"
        "D\0deleted.toml\0"
        "R100\0old name.toml\0new\tname.toml\0"
        "C085\0src/base.toml\0dst/copy\nline.toml\0"
        "T\0yapılandırma_şğü.toml\0"
    )

    entries = parse_name_status_z(raw)

    assert entries == [
        ChangedFileEntry(FileChangeStatus.ADDED, None, "added.toml", None),
        ChangedFileEntry(FileChangeStatus.MODIFIED, "modified.toml", "modified.toml", None),
        ChangedFileEntry(FileChangeStatus.DELETED, "deleted.toml", None, None),
        ChangedFileEntry(FileChangeStatus.RENAMED, "old name.toml", "new\tname.toml", 100),
        ChangedFileEntry(FileChangeStatus.COPIED, "src/base.toml", "dst/copy\nline.toml", 85),
        ChangedFileEntry(
            FileChangeStatus.TYPE_CHANGED,
            "yapılandırma_şğü.toml",
            "yapılandırma_şğü.toml",
            None,
        ),
    ]


@pytest.mark.parametrize(
    "malformed",
    [
        "X\0file.toml\0",
        "A\0",
        "R100\0only-old.toml\0",
        "R999\0a.toml\0b.toml\0",
        "M100\0file.toml\0",
    ],
)
def test_parse_name_status_z_rejects_malformed_records(malformed):
    with pytest.raises(GitClientError):
        parse_name_status_z(malformed)


def test_exact_normalized_suffix_matching_and_build_logic_rules():
    normalized = normalize_extensions([" toml ", ".KTS", "gradle.kts", "", ".", "TOML"])
    assert normalized == (".toml", ".kts", ".gradle.kts")

    assert matches_monitored_path("app.toml", normalized) is True
    assert matches_monitored_path("APP.TOML", normalized) is True
    assert matches_monitored_path("settings.gradle.kts", normalized) is True
    assert matches_monitored_path("build-logic/convention.txt", normalized) is True
    assert matches_monitored_path("sub/build-logic/README.md", normalized) is True

    assert matches_monitored_path("mytoml", normalized) is False
    assert matches_monitored_path(".toml", normalized) is False
    assert matches_monitored_path("dir.toml/notes.txt", normalized) is False
    assert matches_monitored_path("notes.txt", normalized) is False
    assert matches_monitored_path("dir/file\nline.toml", normalized) is True


def test_monitoring_rules_match_both_old_and_new_paths_for_renames_and_copies():
    renamed_out = ChangedFileEntry(FileChangeStatus.RENAMED, "app.toml", "app.txt", 100)
    renamed_in = ChangedFileEntry(FileChangeStatus.RENAMED, "app.txt", "app.toml", 100)
    copied_out = ChangedFileEntry(FileChangeStatus.COPIED, "app.toml", "copy.txt", 100)
    copied_in = ChangedFileEntry(FileChangeStatus.COPIED, "base.txt", "copy.toml", 100)
    moved_out_build_logic = ChangedFileEntry(
        FileChangeStatus.RENAMED,
        "build-logic/plugin.txt",
        "docs/plugin.txt",
        100,
    )
    unrelated_rename = ChangedFileEntry(FileChangeStatus.RENAMED, "a.txt", "b.txt", 100)

    assert matches_monitoring_rules(renamed_out, ["toml"]) is True
    assert matches_monitoring_rules(renamed_in, ["toml"]) is True
    assert matches_monitoring_rules(copied_out, ["toml"]) is True
    assert matches_monitoring_rules(copied_in, ["toml"]) is True
    assert matches_monitoring_rules(moved_out_build_logic, ["toml"]) is True
    assert matches_monitoring_rules(unrelated_rename, ["toml"]) is False


def test_integration_all_file_statuses_detected_and_reported(git_repo, monkeypatch):
    git_repo.write("mod.toml", "a = 1\n")
    git_repo.write("del.toml", "gone = true\n")
    git_repo.write("ren.toml", "line1\nline2\nline3\nline4\n")
    git_repo.write("src.toml", "k1 = 1\nk2 = 2\nk3 = 3\nk4 = 4\n")
    git_repo.write("type.toml", "regular = true\n")
    git_repo.commit_all("base files", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/all-statuses")
    git_repo.write("add.toml", "fresh = true\n")
    git_repo.write("mod.toml", "a = 2\n")
    git_repo.delete("del.toml")
    git_repo.run("mv", "ren.toml", "ren_new.toml")
    git_repo.write("copy.toml", "k1 = 1\nk2 = 2\nk3 = 3\nk4 = 4\n")
    (git_repo.path / "type.toml").unlink()
    os.symlink("mod.toml", git_repo.path / "type.toml")
    commit = git_repo.commit_all("exercise all statuses", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    context = ScanContext.from_branch_scan(
        git_repo.path,
        "development",
        "feature/all-statuses",
        head_commit=commit,
    )
    entries = {entry.path: entry for entry in discover_changed_files(context, ["toml"])}

    assert entries["add.toml"].status is FileChangeStatus.ADDED
    assert entries["add.toml"].old_path is None
    assert entries["add.toml"].new_path == "add.toml"

    assert entries["mod.toml"].status is FileChangeStatus.MODIFIED
    assert entries["mod.toml"].old_path == "mod.toml"
    assert entries["mod.toml"].new_path == "mod.toml"

    assert entries["del.toml"].status is FileChangeStatus.DELETED
    assert entries["del.toml"].old_path == "del.toml"
    assert entries["del.toml"].new_path is None

    assert entries["ren_new.toml"].status is FileChangeStatus.RENAMED
    assert entries["ren_new.toml"].old_path == "ren.toml"
    assert entries["ren_new.toml"].new_path == "ren_new.toml"
    assert entries["ren_new.toml"].similarity == 100

    assert entries["copy.toml"].status is FileChangeStatus.COPIED
    assert entries["copy.toml"].old_path == "src.toml"
    assert entries["copy.toml"].new_path == "copy.toml"
    assert entries["copy.toml"].similarity == 100

    assert entries["type.toml"].status is FileChangeStatus.TYPE_CHANGED
    assert entries["type.toml"].old_path == "type.toml"
    assert entries["type.toml"].new_path == "type.toml"

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/all-statuses"
    _set_env(monkeypatch, env)
    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        result = RUNNER.invoke(app, ["scan"])

    assert result.exit_code == EXIT_SUCCESS
    smtp.send_message.assert_called_once()
    body = decode_html_body(smtp.send_message.call_args[0][0])

    assert "<b>add.toml</b> (added; 1 added, 0 deleted)" in body
    assert "<b>mod.toml</b> (modified; 1 added, 1 deleted)" in body
    assert "<b>del.toml</b> (deleted; 0 added, 1 deleted)" in body
    assert "<b>ren.toml → ren_new.toml</b> (renamed 100%; 0 added, 0 deleted; no text diff)" in body
    assert "<b>src.toml → copy.toml</b> (copied 100%; 0 added, 0 deleted; no text diff)" in body
    assert "<b>type.toml</b> (type-changed; 1 added, 1 deleted)" in body
    # Privacy-first default omits raw lines and author names
    assert "fresh = true" not in body
    assert "gone = true" not in body
    assert "Dev Author" not in body


def test_rename_with_edits_and_rename_out_of_monitored_extension(git_repo):
    git_repo.write("service.toml", "l1 = 1\nl2 = 2\nl3 = 3\nl4 = 4\nl5 = 5\n")
    git_repo.write("legacy.toml", "x = 1\ny = 2\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/rename-variants")
    git_repo.run("mv", "service.toml", "service_v2.toml")
    git_repo.write("service_v2.toml", "l1 = 1\nl2 = 2\nl3 = 3\nl4 = 4\nl5 = 50\n")
    git_repo.run("mv", "legacy.toml", "legacy.txt")
    commit = git_repo.commit_all("rename and edit", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    context = ScanContext.from_branch_scan(
        git_repo.path,
        "development",
        "feature/rename-variants",
        head_commit=commit,
    )
    entries = {entry.path: entry for entry in discover_changed_files(context, ["toml"])}

    assert "service_v2.toml" in entries
    assert "legacy.txt" in entries
    assert entries["legacy.txt"].status is FileChangeStatus.RENAMED
    assert entries["legacy.txt"].old_path == "legacy.toml"
    assert entries["legacy.txt"].new_path == "legacy.txt"

    edited = analyze_changed_file(context, entries["service_v2.toml"], include_authors=False)
    assert edited.status is FileChangeStatus.RENAMED
    assert edited.old_path == "service.toml"
    assert edited.new_path == "service_v2.toml"
    assert edited.similarity is not None and 50 <= edited.similarity < 100
    assert edited.added_count == 1
    assert edited.deleted_count == 1
    assert [line.content for line in edited.lines] == ["l5 = 5", "l5 = 50"]


def test_copy_from_modified_source_isolates_copy_diff_section(git_repo):
    git_repo.write("base.toml", "a = 1\nb = 2\nc = 3\nd = 4\n")
    git_repo.commit_all("add base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/copy-and-edit")
    git_repo.write("base.toml", "a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n")
    git_repo.write("copy.toml", "a = 1\nb = 2\nc = 3\nd = 4\n")
    commit = git_repo.commit_all("modify base and copy", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    context = ScanContext.from_branch_scan(
        git_repo.path,
        "development",
        "feature/copy-and-edit",
        head_commit=commit,
    )
    entries = {entry.path: entry for entry in discover_changed_files(context, ["toml"])}

    copy_change = analyze_changed_file(context, entries["copy.toml"], include_authors=False)
    base_change = analyze_changed_file(context, entries["base.toml"], include_authors=False)

    assert copy_change.status is FileChangeStatus.COPIED
    assert copy_change.old_path == "base.toml"
    assert copy_change.new_path == "copy.toml"
    assert copy_change.similarity == 100
    assert copy_change.lines == ()

    assert base_change.status is FileChangeStatus.MODIFIED
    assert base_change.added_count == 1
    assert [line.content for line in base_change.lines] == ["e = 5"]


def test_zero_line_changes_are_not_discarded_and_trigger_notifications(
    git_repo, monkeypatch, reload_notifier
):
    git_repo.write("mode.toml", "m = 1\n")
    (git_repo.path / "bin.toml").write_bytes(b"\x00\x01\x02\x03old")
    git_repo.write("pure.toml", "same = true\n")
    git_repo.commit_all("base zero-line cases", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/zero-hunks")
    os.chmod(git_repo.path / "mode.toml", 0o755)
    (git_repo.path / "bin.toml").write_bytes(b"\x00\x01\x02\x04new")
    git_repo.run("mv", "pure.toml", "pure_renamed.toml")
    git_repo.write("empty.toml", "")
    commit = git_repo.commit_all("zero-hunk file changes", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    scan_config = ScanConfig(
        repository_path=str(git_repo.path),
        commit_hash=commit,
        base_branch="development",
        source_branch="feature/zero-hunks",
        extensions=("toml",),
        detail_enabled=False,
    )
    metadata = PullRequestMetadata(
        title="Zero-hunk PR",
        base_branch="development",
        source_branch="feature/zero-hunks",
        pr_url="https://git.example.com/myorg/MyProject/_git/myrepo/pullrequest/99",
        trusted_hosts=frozenset({"git.example.com"}),
    )
    outcome = scan_pull_request(scan_config, metadata)

    assert outcome.notification_required is True
    assert outcome.report is not None
    by_path = {item.path: item for item in outcome.report.files}

    assert set(by_path) == {"mode.toml", "bin.toml", "pure_renamed.toml", "empty.toml"}
    assert by_path["mode.toml"].has_mode_change is True
    assert by_path["mode.toml"].lines == ()
    assert by_path["bin.toml"].is_binary is True
    assert by_path["bin.toml"].lines == ()
    assert by_path["pure_renamed.toml"].status is FileChangeStatus.RENAMED
    assert by_path["pure_renamed.toml"].lines == ()
    assert by_path["empty.toml"].status is FileChangeStatus.ADDED
    assert by_path["empty.toml"].lines == ()

    # Verify legacy pr_diff_tracker.py wrapper also sends email for zero-hunk changes
    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/zero-hunks"
    notifier = reload_notifier(**env)
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    assert exit_code == 0
    smtp.send_message.assert_called_once()
    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "<b>mode.toml</b> (modified; mode changed; 0 added, 0 deleted)" in body
    assert "<b>bin.toml</b> (modified; binary file; 0 added, 0 deleted)" in body
    assert "<b>pure.toml → pure_renamed.toml</b> (renamed 100%; 0 added, 0 deleted; no text diff)" in body
    assert "<b>empty.toml</b> (added; 0 added, 0 deleted; no text diff)" in body


def test_unicode_spaces_tabs_and_newlines_in_filenames(git_repo, monkeypatch):
    filenames = (
        "yapılandırma_şğü.toml",
        "dir with spaces/file name.toml",
        "tab\tname.toml",
        "line\nbreak.toml",
    )
    for name in filenames:
        git_repo.write(name, "v = 1\n")
    git_repo.commit_all("add special filenames", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/special-names")
    for name in filenames:
        git_repo.write(name, "v = 2\n")
    commit = git_repo.commit_all("edit special filenames", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    context = ScanContext.from_branch_scan(
        git_repo.path,
        "development",
        "feature/special-names",
        head_commit=commit,
    )
    discovered = discover_changed_files(context, ["toml"])
    discovered_paths = {entry.path for entry in discovered}

    assert discovered_paths == set(filenames)
    for entry in discovered:
        change = analyze_changed_file(context, entry, include_authors=False)
        assert change is not None
        assert change.added_count == 1
        assert change.deleted_count == 1


def test_diverged_target_deletions_and_renames_do_not_leak_into_pr_scan(git_repo):
    git_repo.write("pr.toml", "v = 1\n")
    git_repo.write("target_del.toml", "t = 1\n")
    git_repo.write("target_ren.toml", "r = 1\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/pr-side")
    git_repo.write("pr.toml", "v = 2\n")
    head_sha = git_repo.commit_all("pr edit", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    git_repo.checkout("development")
    git_repo.delete("target_del.toml")
    git_repo.run("mv", "target_ren.toml", "target_renamed.toml")
    git_repo.commit_all("target side churn", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.checkout("feature/pr-side")

    context = ScanContext.from_branch_scan(
        git_repo.path,
        "development",
        "feature/pr-side",
        head_commit=head_sha,
    )
    entries = discover_changed_files(context, ["toml"])

    assert [entry.path for entry in entries] == ["pr.toml"]
    assert entries[0].status is FileChangeStatus.MODIFIED


def test_git_client_copy_detection_threshold_and_find_copies_harder_tradeoff(git_repo):
    git_repo.write("orig.toml", "a = 1\nb = 2\nc = 3\n")
    git_repo.commit_all("add orig", "Base Author", "base@example.com")
    base_sha = git_repo.head()

    git_repo.write("cloned.toml", "a = 1\nb = 2\nc = 3\n")
    head_sha = git_repo.commit_all("copy unmodified orig", "Dev Author", "dev@example.com")

    client = GitClient(cwd=git_repo.path)
    harder = client.diff_name_status(base_sha, head_sha, find_copies_harder=True)
    default_only_modified = client.diff_name_status(
        base_sha,
        head_sha,
        find_copies_harder=False,
    )

    assert harder == [ChangedFileEntry(FileChangeStatus.COPIED, "orig.toml", "cloned.toml", 100)]
    assert default_only_modified == [
        ChangedFileEntry(FileChangeStatus.ADDED, None, "cloned.toml", None)
    ]


def test_html_report_escapes_renamed_old_and_new_paths():
    report = PullRequestReport(
        title="Rename check",
        base_branch="development",
        pr_url=None,
        files=(
            FileChange(
                path="<new>.toml",
                lines=(),
                status=FileChangeStatus.RENAMED,
                old_path="<old>.toml",
                new_path="<new>.toml",
                similarity=100,
            ),
        ),
        detail_enabled=False,
    )

    html = render_html_report(report, {"git.example.com"})

    assert "<old>" not in html
    assert "<new>" not in html
    assert "&lt;old&gt;.toml → &lt;new&gt;.toml" in html
    assert "renamed 100%" in html
