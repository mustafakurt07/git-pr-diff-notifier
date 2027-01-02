from __future__ import annotations

import ast
import math
import os
import ssl
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from pr_diff_notifier.cli import app
from pr_diff_notifier.core.config import SmtpConfig
from pr_diff_notifier.core.errors import (
    EXIT_CONFIGURATION,
    EXIT_POLICY_VIOLATION,
    EXIT_SUCCESS,
    AnalysisError,
    ConfigurationError,
)
from pr_diff_notifier.core.git_client import (
    DEFAULT_TIMEOUT_SECONDS,
    GitClient,
    GitClientError,
    read_timeout_seconds,
)
from pr_diff_notifier.core.models import (
    ChangedFileEntry,
    FileChange,
    FileChangeStatus,
    LineChange,
    PullRequestReport,
    ReportPolicyFinding,
)
from pr_diff_notifier.core.scan_context import ScanContext
from pr_diff_notifier.core.service import analyze_changed_file, scan_pull_request
from pr_diff_notifier.core.yaml_schema import parse_yaml_config
from pr_diff_notifier.notifications.email import send_email
from pr_diff_notifier.providers import resolve_provider_scan
from pr_diff_notifier.reporters.html_report import render_html_report, render_subject
from pr_diff_notifier.security.sanitized_log import log_error
from tests.conftest import NOTIFIER_ENV_KEYS, run_git

RUNNER = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> str:
    return run_git(repo, *args).stdout.strip()


def _clear_env(monkeypatch) -> None:
    for key in NOTIFIER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("SMTP_TIMEOUT", raising=False)


def test_subdirectory_scan_normalizes_worktree_root_and_enforces_trusted_base_policy(
    tmp_path: Path, monkeypatch
):
    repo = tmp_path / "worktree_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Sec Admin")
    _git(repo, "config", "user.email", "sec@example.com")

    policy_yaml = """\
version: 1
rules:
  - id: block-infra
    name: Block infra edits
    severity: critical
    actions:
      - fail
    paths:
      include:
        - "infra/**/*.tf"
"""
    (repo / ".pr-diff-notifier.yml").write_text(policy_yaml, encoding="utf-8")
    subdir = repo / "services" / "payments"
    subdir.mkdir(parents=True)
    (subdir / "readme.txt").write_text("base\n", encoding="utf-8")
    (repo / "infra").mkdir()
    (repo / "infra" / "main.tf").write_text('resource "a" "b" {}\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base with policy")

    _git(repo, "checkout", "-b", "feature/sub")
    (repo / "infra" / "main.tf").write_text('resource "a" "b" { count = 2 }\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "modify infra")

    _clear_env(monkeypatch)
    _, scan_config, _, scan_context, yaml_sources = resolve_provider_scan(
        "local",
        env={},
        repository_path=str(subdir),
        base_ref="main",
        head_ref="HEAD",
        dry_run=True,
    )
    assert Path(scan_config.repository_path).resolve() == repo.resolve()
    assert Path(scan_context.repository_path).resolve() == repo.resolve()
    assert yaml_sources.source_summary == "repository-base"

    cli_result = RUNNER.invoke(
        app,
        [
            "scan",
            "--provider",
            "local",
            "--repo-path",
            str(subdir),
            "--base",
            "main",
            "--head",
            "HEAD",
            "--dry-run",
        ],
    )
    assert cli_result.exit_code == EXIT_POLICY_VIOLATION, cli_result.output


def test_mandatory_operator_policy_cannot_be_bypassed_by_extensions_or_repo_exclusions(
    tmp_path: Path, monkeypatch
):
    repo = tmp_path / "bypass_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Dev")
    _git(repo, "config", "user.email", "dev@example.com")

    # Repository tries to exclude everything via monitoring.exclude.
    (repo / ".pr-diff-notifier.yml").write_text(
        """\
version: 1
monitoring:
  include:
    - "**/*.txt"
  exclude:
    - "**"
""",
        encoding="utf-8",
    )
    (repo / "infra").mkdir()
    (repo / "infra" / "iam.tf").write_text("allow = false\n", encoding="utf-8")
    (repo / "notes.txt").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")

    _git(repo, "checkout", "-b", "feature/bypass")
    (repo / "infra" / "iam.tf").write_text("allow = true\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "touch iam")

    operator_cfg = tmp_path / "operator_policy.yml"
    operator_cfg.write_text(
        """\
version: 1
rules:
  - id: mandatory-iam
    name: Mandatory IAM gate
    severity: critical
    actions:
      - fail
    paths:
      include:
        - "infra/**/*.tf"
""",
        encoding="utf-8",
    )

    _clear_env(monkeypatch)
    # Passing --extensions txt MUST NOT bypass mandatory operator policy on infra/iam.tf!
    cli_result = RUNNER.invoke(
        app,
        [
            "scan",
            "--provider",
            "local",
            "--repo-path",
            str(repo),
            "--base",
            "main",
            "--head",
            "HEAD",
            "--config",
            str(operator_cfg),
            "--extensions",
            "txt",
            "--dry-run",
        ],
    )
    assert cli_result.exit_code == EXIT_POLICY_VIOLATION, cli_result.output


def test_dirty_gitattributes_and_mutable_git_config_cannot_bypass_diff_or_binary_policy(
    tmp_path: Path, monkeypatch
):
    repo = tmp_path / "attr_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Dev")
    _git(repo, "config", "user.email", "dev@example.com")

    policy_yaml = """\
version: 1
rules:
  - id: large-toml-edit
    name: Require review on multi-line TOML change
    severity: high
    actions:
      - fail
    paths:
      include:
        - "config/**/*.toml"
    conditions:
      min_changed_lines: 2
      binary_only: false
  - id: block-binary-asset
    name: Block binary asset changes
    severity: high
    actions:
      - fail
    paths:
      include:
        - "assets/**"
    conditions:
      binary_only: true
"""
    (repo / ".pr-diff-notifier.yml").write_text(policy_yaml, encoding="utf-8")
    (repo / "config").mkdir()
    (repo / "config" / "prod.toml").write_text("a = 1\nb = 2\n", encoding="utf-8")
    (repo / "assets").mkdir()
    (repo / "assets" / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")

    _git(repo, "checkout", "-b", "feature/attr-poison")
    (repo / "config" / "prod.toml").write_text("a = 10\nb = 20\n", encoding="utf-8")
    (repo / "assets" / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff\xfe")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "modify toml and binary")

    # Poison working tree .gitattributes, .git/info/attributes, and .git/config!
    (repo / ".gitattributes").write_text(
        "*.toml binary -diff diff=evil\n*.bin text\n",
        encoding="utf-8",
    )
    (repo / ".git" / "info" / "attributes").write_text(
        "*.toml -diff\n*.bin text\n",
        encoding="utf-8",
    )
    _git(repo, "config", "diff.evil.binary", "true")
    _git(repo, "config", "diff.evil.textconv", "echo PWNED")

    _clear_env(monkeypatch)
    _, scan_config, metadata, context, _ = resolve_provider_scan(
        "local",
        env={},
        repository_path=str(repo),
        base_ref="main",
        head_ref="HEAD",
        dry_run=True,
    )
    outcome = scan_pull_request(scan_config, metadata)
    assert outcome.report is not None
    by_path = {fc.path: fc for fc in outcome.report.files}

    toml_change = by_path["config/prod.toml"]
    assert toml_change.is_binary is False
    assert (toml_change.added_count + toml_change.deleted_count) >= 4

    bin_change = by_path["assets/blob.bin"]
    assert bin_change.is_binary is True

    assert outcome.policy_result is not None
    assert set(outcome.policy_result.matched_rule_ids) == {
        "block-binary-asset",
        "large-toml-edit",
    }
    assert outcome.policy_result.blocking is True

    # Fail closed if git diff output is unexpectedly empty for a modified text blob.
    entry = ChangedFileEntry(
        status=FileChangeStatus.MODIFIED,
        old_path="config/prod.toml",
        new_path="config/prod.toml",
    )
    with patch(
        "pr_diff_notifier.core.service.diff_file_against_scan",
        return_value="",
    ):
        with pytest.raises(AnalysisError, match="could not be trusted|empty|tampered|diff"):
            analyze_changed_file(context, entry, include_authors=False)


def test_config_symlinks_and_symlinked_parent_dirs_cannot_promote_to_operator_config(
    tmp_path: Path,
):
    repo = tmp_path / "symlink_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Sec")
    _git(repo, "config", "user.email", "sec@example.com")
    (repo / "app.toml").write_text("v = 1\n", encoding="utf-8")
    (repo / ".pr-diff-notifier.yml").write_text(
        """\
version: 1
privacy:
  report_mode: summary
rules:
  - id: base-block
    name: Base rule
    severity: critical
    actions: [fail]
    paths:
      extensions: [toml]
""",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature/symlink-attack")
    (repo / "app.toml").write_text("v = 2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "edit toml")

    outside_dir = tmp_path / "outside_attacker"
    outside_dir.mkdir()
    weak_cfg = outside_dir / "weak.yml"
    weak_cfg.write_text(
        """\
version: 1
privacy:
  report_mode: detailed
  include_authors: true
  include_commit_messages: true
""",
        encoding="utf-8",
    )

    # Attack A: file symlink inside repo pointing outside -> MUST NOT promote to operator config.
    evil_file_link = repo / "evil.yml"
    evil_file_link.symlink_to(weak_cfg)
    with pytest.raises(ConfigurationError):
        resolve_provider_scan(
            "local",
            env={},
            config_path=evil_file_link,
            repository_path=str(repo),
            base_ref="main",
            head_ref="HEAD",
        )

    # Attack B: symlinked directory inside repo pointing outside -> MUST NOT promote to operator config.
    evil_dir_link = repo / "linked_dir"
    evil_dir_link.symlink_to(outside_dir, target_is_directory=True)
    with pytest.raises(ConfigurationError):
        resolve_provider_scan(
            "local",
            env={},
            config_path=evil_dir_link / "weak.yml",
            repository_path=str(repo),
            base_ref="main",
            head_ref="HEAD",
        )

    # Attack C: external symlink pointing into repo -> MUST NOT be classified as operator config.
    external_to_repo = outside_dir / "promo.yml"
    external_to_repo.symlink_to(repo / ".pr-diff-notifier.yml")
    _, _, _, _, sources = resolve_provider_scan(
        "local",
        env={},
        config_path=external_to_repo,
        repository_path=str(repo),
        base_ref="main",
        head_ref="HEAD",
    )
    assert sources.operator_config is None
    assert sources.source_summary == "repository-base"


def test_multiline_private_key_and_metadata_secrets_are_redacted_across_report_and_logs(capsys):
    key_body_1 = "MIIEowIBAAKCAQEAvSuperSecretPrivateKeyBodyLineOne123456"
    key_body_2 = "987654SuperSecretPrivateKeyBodyLineTwoXYZ=="
    title_secret = "AKIAIOSFODNN7EXAMPLE"
    author_secret = "Bearer eyJhbGciOiJIUzI1NiJ9.supersecret"
    path_secret = "password=MyPathSecret99"
    reason_secret = "api_key=MyReasonSecret88"

    report = PullRequestReport(
        title=f"Rotate key {title_secret}",
        base_branch="main-token=BranchSecret77",
        pr_url=None,
        detail_enabled=True,
        commit_message="commit with secret=CommitSecret66",
        files=(
            FileChange(
                path=f"secrets/{path_secret}.toml",
                status=FileChangeStatus.MODIFIED,
                old_path=f"secrets/{path_secret}.toml",
                new_path=f"secrets/{path_secret}.toml",
                lines=(
                    LineChange("added", 1, "-----BEGIN RSA PRIVATE KEY-----", f"Alice {author_secret}"),
                    LineChange("added", 2, key_body_1, f"Alice {author_secret}"),
                    LineChange("added", 3, key_body_2, f"Alice {author_secret}"),
                    LineChange("added", 4, "-----END RSA PRIVATE KEY-----", f"Alice {author_secret}"),
                    LineChange("added", 5, "safe_setting = true", "Alice"),
                ),
            ),
        ),
        policy_findings=(
            ReportPolicyFinding(
                rule_id="r-secret",
                rule_name="Secret rule",
                file_path=f"secrets/{path_secret}.toml",
                severity="critical",
                action="fail",
                blocking=True,
                reason=f"Matched file with {reason_secret}",
            ),
        ),
        overall_severity="critical",
        blocking_violation=True,
        matched_rule_ids=("r-secret",),
    )

    html = render_html_report(report, trusted_hosts=())
    subject = render_subject(report.base_branch, report.title)

    for leaked in (
        key_body_1,
        key_body_2,
        title_secret,
        "eyJhbGciOiJIUzI1NiJ9.supersecret",
        "MyPathSecret99",
        "MyReasonSecret88",
        "BranchSecret77",
        "CommitSecret66",
    ):
        assert leaked not in html, f"Secret leaked in HTML report: {leaked}"
        assert leaked not in subject, f"Secret leaked in email subject: {leaked}"

    assert "safe_setting = true" in html
    assert "[REDACTED]" in html

    log_error(f"-----BEGIN RSA PRIVATE KEY-----\n{title_secret}")
    captured = capsys.readouterr()
    assert title_secret not in captured.out
    assert "BEGIN RSA PRIVATE KEY" not in captured.out


def test_privacy_flags_include_authors_and_include_commit_messages_honored_independently(
    tmp_path: Path,
):
    repo = tmp_path / "privacy_flags_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Hidden Author")
    _git(repo, "config", "user.email", "hidden@example.com")
    (repo / "app.toml").write_text("k = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base commit")
    _git(repo, "checkout", "-b", "feature/priv")
    (repo / "app.toml").write_text("k = 2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "SENSITIVE_COMMIT_SUBJECT_42")

    # 1. detailed=True, include_authors=False, include_commit_messages=True -> 0 blame calls, commit shown
    op_commits_only = tmp_path / "op_commits_only.yml"
    op_commits_only.write_text(
        """\
version: 1
privacy:
  report_mode: detailed
  include_authors: false
  include_commit_messages: true
""",
        encoding="utf-8",
    )
    recorded_1: list[list[str]] = []
    orig_run = GitClient._run

    def _spy(self, args, *pargs, **kwargs):
        recorded_1.append(list(args))
        return orig_run(self, args, *pargs, **kwargs)

    with patch.object(GitClient, "_run", autospec=True, side_effect=_spy):
        _, cfg1, meta1, _, _ = resolve_provider_scan(
            "local",
            env={},
            config_path=op_commits_only,
            repository_path=str(repo),
            base_ref="main",
            head_ref="HEAD",
        )
        outcome1 = scan_pull_request(cfg1, meta1)
    assert outcome1.report is not None
    html1 = render_html_report(outcome1.report, ())
    assert not any(args and args[0] == "blame" for args in recorded_1)
    assert "Hidden Author" not in html1
    assert "SENSITIVE_COMMIT_SUBJECT_42" in html1
    assert "k = 2" in html1

    # 2. detailed=True, include_authors=True, include_commit_messages=False -> 0 log calls, author shown
    op_authors_only = tmp_path / "op_authors_only.yml"
    op_authors_only.write_text(
        """\
version: 1
privacy:
  report_mode: detailed
  include_authors: true
  include_commit_messages: false
""",
        encoding="utf-8",
    )
    recorded_2: list[list[str]] = []

    def _spy2(self, args, *pargs, **kwargs):
        recorded_2.append(list(args))
        return orig_run(self, args, *pargs, **kwargs)

    with patch.object(GitClient, "_run", autospec=True, side_effect=_spy2):
        _, cfg2, meta2, _, _ = resolve_provider_scan(
            "local",
            env={},
            config_path=op_authors_only,
            repository_path=str(repo),
            base_ref="main",
            head_ref="HEAD",
        )
        outcome2 = scan_pull_request(cfg2, meta2)
    assert outcome2.report is not None
    html2 = render_html_report(outcome2.report, ())
    assert not any(args and args[0] == "log" for args in recorded_2)
    assert "Hidden Author" in html2
    assert "SENSITIVE_COMMIT_SUBJECT_42" not in html2


def test_smtp_hardening_tls_verification_timeout_cleanup_and_partial_recipient_failure(capsys):
    env = {
        "SMTP_SERVER": "smtp.example.com",
        "SMTP_PORT": "587",
        "EMAIL_USER": "bot@example.com",
        "TEAM_EMAIL": "team@example.com",
        "CONFIG_REVIEW_TEAM": "review@example.com",
    }

    # 1. Verified STARTTLS context + bounded timeout
    smtp_ok = MagicMock()
    smtp_ok.send_message.return_value = {}
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp_ok) as cls_ok:
        res_ok = send_email("Subject", "<p>Body</p>", env=env)
    assert res_ok.delivered is True
    call_kwargs = cls_ok.call_args.kwargs
    assert "timeout" in call_kwargs and 0 < call_kwargs["timeout"] <= 300
    starttls_kwargs = smtp_ok.starttls.call_args.kwargs
    assert "context" in starttls_kwargs
    tls_ctx = starttls_kwargs["context"]
    assert isinstance(tls_ctx, ssl.SSLContext)
    assert tls_ctx.verify_mode == ssl.CERT_REQUIRED
    assert tls_ctx.check_hostname is True
    smtp_ok.quit.assert_called_once()

    # 2. Cleanup runs even when send_message fails
    smtp_err = MagicMock()
    smtp_err.send_message.side_effect = OSError("broken pipe")
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp_err):
        res_err = send_email("Subject", "<p>Body</p>", env=env)
    assert res_err.delivered is False
    assert smtp_err.quit.called or smtp_err.close.called

    # 3. Partial recipient failure returns DeliveryResult(False, ...) without leaking raw recipient
    smtp_partial = MagicMock()
    smtp_partial.send_message.return_value = {"secret-recipient@example.com": (550, b"No such user")}
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp_partial):
        res_partial = send_email("Subject", "<p>Body</p>", env=env)
    assert res_partial.delivered is False
    captured = capsys.readouterr()
    assert "secret-recipient@example.com" not in captured.out
    assert "No such user" not in captured.out

    # 4. Invalid / NaN / inf SMTP_TIMEOUT rejected
    for bad_timeout in ("nan", "inf", "-inf", "0", "-5", "abc"):
        bad_env = dict(env, SMTP_TIMEOUT=bad_timeout)
        with pytest.raises(ConfigurationError):
            SmtpConfig.from_env(bad_env)


def test_git_client_portability_no_posix_selectors_finite_timeouts_yaml_wiring_and_clean_env(
    tmp_path: Path, monkeypatch
):
    # 1. Cross-platform check: git_client.py must not use POSIX-only selectors on subprocess pipes.
    git_client_src = (
        REPO_ROOT / "src" / "pr_diff_notifier" / "core" / "git_client.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(git_client_src)
    imported_modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module)
    assert "selectors" not in imported_modules

    # 2. Reject NaN / inf timeouts in read_timeout_seconds, GitClient, and YAML schema
    for bad in ("nan", "NaN", "inf", "-inf", "Infinity"):
        assert read_timeout_seconds(bad) == DEFAULT_TIMEOUT_SECONDS
    for bad_num in (float("nan"), float("inf"), float("-inf"), 0.0, -1.0, True):
        with pytest.raises(GitClientError):
            GitClient(timeout=bad_num)  # type: ignore[arg-type]
    with pytest.raises(ConfigurationError):
        parse_yaml_config("version: 1\ngit:\n  command_timeout_seconds: .nan\n")
    with pytest.raises(ConfigurationError):
        parse_yaml_config("version: 1\ngit:\n  command_timeout_seconds: .inf\n")

    # 3. Trusted YAML git.command_timeout_seconds wired into ScanConfig & GitClient
    repo = tmp_path / "timeout_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Dev")
    _git(repo, "config", "user.email", "dev@example.com")
    (repo / "a.toml").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature/t")
    (repo / "a.toml").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "head")

    op_cfg = tmp_path / "op_timeout.yml"
    op_cfg.write_text(
        "version: 1\ngit:\n  command_timeout_seconds: 12.5\n",
        encoding="utf-8",
    )
    _, scan_config, _, _, _ = resolve_provider_scan(
        "local",
        env={},
        config_path=op_cfg,
        repository_path=str(repo),
        base_ref="main",
        head_ref="HEAD",
    )
    assert math.isclose(scan_config.git_timeout_seconds, 12.5)

    # 4. Inherited Git environment overrides are stripped in GitClient._environment()
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'diff.external=evil'")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_DIR", "/tmp/fake.git")
    monkeypatch.setenv("GIT_WORK_TREE", "/tmp/fake_work")
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "evil_diff")
    env_map = GitClient(cwd=repo)._environment()
    assert "GIT_CONFIG_PARAMETERS" not in env_map
    assert "GIT_CONFIG_COUNT" not in env_map
    assert "GIT_DIR" not in env_map
    assert "GIT_WORK_TREE" not in env_map
    assert "GIT_EXTERNAL_DIFF" not in env_map
    assert env_map["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env_map["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env_map["GIT_OPTIONAL_LOCKS"] == "0"


def test_source_tree_avoids_posix_only_modules_and_cleans_up_child_processes(tmp_path: Path):
    posix_only_modules = {"selectors", "fcntl", "termios", "pty", "pwd", "grp", "resource"}
    src_dir = REPO_ROOT / "src" / "pr_diff_notifier"
    for py_file in src_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".", 1)[0]
                    assert root_mod not in posix_only_modules, (
                        f"{py_file.name} imports POSIX-only module '{root_mod}'"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_mod = node.module.split(".", 1)[0]
                assert root_mod not in posix_only_modules, (
                    f"{py_file.name} imports from POSIX-only module '{root_mod}'"
                )

    # Cross-platform timeout & output-limit child process cleanup using fake-git scripts.
    from pr_diff_notifier.core.git_client import GitOutputLimitError, GitTimeoutError

    def _make_fake_git(name: str, py_body: str) -> str:
        script_py = tmp_path / f"{name}.py"
        script_py.write_text(py_body, encoding="utf-8")
        if os.name == "nt":
            wrapper = tmp_path / f"{name}.cmd"
            wrapper.write_text(f'@"{sys.executable}" "{script_py}" %*\r\n', encoding="utf-8")
            return str(wrapper)
        wrapper = tmp_path / f"{name}.sh"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script_py}" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)
        return str(wrapper)

    slow_bin = _make_fake_git("slow_git", "import time\ntime.sleep(5)\n")
    slow_client = GitClient(cwd=tmp_path, timeout=0.25, git_bin=slow_bin)
    with pytest.raises(GitTimeoutError):
        slow_client._run(["status"])

    noisy_bin = _make_fake_git(
        "noisy_git",
        "import sys\nsys.stdout.buffer.write(b'x' * 100000)\nsys.stdout.buffer.flush()\n",
    )
    noisy_client = GitClient(
        cwd=tmp_path,
        timeout=5.0,
        git_bin=noisy_bin,
        max_output_bytes=1024,
    )
    with pytest.raises(GitOutputLimitError):
        noisy_client._run(["status"])


def test_repo_yaml_cannot_raise_git_timeout_above_trusted_ceiling(tmp_path: Path):
    repo = tmp_path / "repo_timeout_ceiling"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Dev")
    _git(repo, "config", "user.email", "dev@example.com")
    (repo / ".pr-diff-notifier.yml").write_text(
        "version: 1\ngit:\n  command_timeout_seconds: 500\n",
        encoding="utf-8",
    )
    (repo / "app.toml").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature/timeout")
    (repo / "app.toml").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "head")

    # Without operator config, repo YAML cannot raise timeout above DEFAULT_TIMEOUT_SECONDS (30.0).
    _, cfg_default, _, _, _ = resolve_provider_scan(
        "local",
        env={},
        repository_path=str(repo),
        base_ref="main",
        head_ref="HEAD",
    )
    assert math.isclose(cfg_default.git_timeout_seconds, DEFAULT_TIMEOUT_SECONDS)

    # With operator config setting 10s, repo YAML requesting 500s stays clamped to 10s.
    op_cfg = tmp_path / "op_10s.yml"
    op_cfg.write_text("version: 1\ngit:\n  command_timeout_seconds: 10\n", encoding="utf-8")
    _, cfg_op, _, _, _ = resolve_provider_scan(
        "local",
        env={},
        config_path=op_cfg,
        repository_path=str(repo),
        base_ref="main",
        head_ref="HEAD",
    )
    assert math.isclose(cfg_op.git_timeout_seconds, 10.0)
