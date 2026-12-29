from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from pr_diff_notifier.cli import app
from pr_diff_notifier.core.errors import (
    EXIT_ANALYSIS,
    EXIT_CONFIGURATION,
    EXIT_POLICY_VIOLATION,
    EXIT_SUCCESS,
    AnalysisError,
    ConfigurationError,
)
from pr_diff_notifier.core.git_client import (
    GitClient,
    GitNotFoundError,
    GitRepositoryError,
)
from pr_diff_notifier.core.models import ProviderContext
from pr_diff_notifier.core.service import scan_pull_request
from pr_diff_notifier.providers import (
    AzureDevOpsProvider,
    LocalGitProvider,
    Provider,
    resolve_provider_scan,
    select_provider,
)
from tests.conftest import NOTIFIER_ENV_KEYS, decode_html_body, run_git
from tests.test_notifier_main import _base_env

RUNNER = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[1]


def git_run(repo: Path, *args: str) -> str:
    return run_git(repo, *args).stdout.strip()

READ_ONLY_GIT_SUBCOMMANDS = frozenset(
    {"rev-parse", "merge-base", "diff", "cat-file", "ls-tree", "blame", "log", "symbolic-ref"}
)
FORBIDDEN_NETWORK_OR_WRITE_GIT_SUBCOMMANDS = frozenset(
    {
        "fetch",
        "pull",
        "push",
        "clone",
        "ls-remote",
        "remote",
        "submodule",
        "checkout",
        "switch",
        "reset",
        "merge",
        "rebase",
        "commit",
        "add",
        "clean",
        "stash",
    }
)


def _clear_all_notifier_env(monkeypatch) -> None:
    for key in NOTIFIER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key in (
        "GITHUB_ACTIONS",
        "GITHUB_REPOSITORY",
        "GITHUB_BASE_REF",
        "GITHUB_HEAD_REF",
        "GITLAB_CI",
        "CI_MERGE_REQUEST_TARGET_BRANCH_NAME",
    ):
        monkeypatch.delenv(key, raising=False)


def _set_env(monkeypatch, values: dict[str, str | None]) -> None:
    _clear_all_notifier_env(monkeypatch)
    for key, value in values.items():
        if value is not None:
            monkeypatch.setenv(key, str(value))


def _init_main_and_feature_repo(tmp_path: Path, name: str = "local_repo") -> tuple[Path, str, str]:
    repo = tmp_path / name
    repo.mkdir()
    git_run(repo, "init", "-b", "main")
    git_run(repo, "config", "user.name", "Local Base")
    git_run(repo, "config", "user.email", "base@example.com")
    (repo / "config.toml").write_text("[app]\nversion = 1\n", encoding="utf-8")
    git_run(repo, "add", "config.toml")
    git_run(repo, "commit", "-m", "initial base commit")
    base_sha = git_run(repo, "rev-parse", "HEAD")

    git_run(repo, "checkout", "-b", "feature/local-change")
    (repo / "config.toml").write_text("[app]\nversion = 2\n", encoding="utf-8")
    git_run(repo, "add", "config.toml")
    git_run(repo, "commit", "-m", "update config in feature")
    head_sha = git_run(repo, "rev-parse", "HEAD")
    return repo, base_sha, head_sha


def test_provider_protocol_and_immutable_provider_context(tmp_path: Path):
    local_provider = LocalGitProvider()
    azure_provider = AzureDevOpsProvider()
    assert isinstance(local_provider, Provider)
    assert isinstance(azure_provider, Provider)
    assert local_provider.name == "local"
    assert azure_provider.name == "azure-devops"

    ctx = local_provider.resolve_context(
        {},
        repository_path=str(tmp_path),
        base_ref="main",
        head_ref="HEAD",
    )
    assert isinstance(ctx, ProviderContext)
    assert ctx.provider_name == "local"
    assert ctx.strict_refs is True
    assert ctx.default_notify is False
    assert ctx.pr_url is None
    assert ctx.trusted_hosts == frozenset()

    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.base_ref = "other"  # type: ignore[misc]


def test_core_engine_contains_no_provider_specific_environment_parsing():
    core_dir = REPO_ROOT / "src" / "pr_diff_notifier" / "core"
    forbidden_env_tokens = (
        "SYSTEM_PULLREQUEST_",
        "BUILD_REPOSITORY_LOCALPATH",
        "BUILD_SOURCEVERSION",
        "SYSTEM_COLLECTIONURI",
        "SYSTEM_TEAMPROJECT",
        "BUILD_REPOSITORY_NAME",
        "GITHUB_ACTIONS",
        "GITHUB_BASE_REF",
        "CI_MERGE_REQUEST_",
    )
    for file_path in core_dir.glob("*.py"):
        source = file_path.read_text(encoding="utf-8")
        for token in forbidden_env_tokens:
            assert token not in source, (
                f"Core module {file_path.name} must not parse provider env var '{token}'"
            )


def test_provider_selection_explicit_and_auto_detection():
    assert isinstance(select_provider("local", env={}), LocalGitProvider)
    assert isinstance(select_provider("azure-devops", env={}), AzureDevOpsProvider)

    # Auto with Azure DevOps env picks AzureDevOpsProvider even when base/head overrides are passed.
    azure_env = {"SYSTEM_PULLREQUEST_PULLREQUESTID": "42"}
    assert isinstance(
        select_provider("auto", env=azure_env, base_ref="main", head_ref="HEAD"),
        AzureDevOpsProvider,
    )

    # Auto without Azure DevOps env picks LocalGitProvider when explicit refs are supplied.
    assert isinstance(
        select_provider("auto", env={}, base_ref="main"),
        LocalGitProvider,
    )
    assert isinstance(
        select_provider("auto", env={}, head_ref="HEAD"),
        LocalGitProvider,
    )

    # Auto with neither Azure DevOps env nor local refs preserves legacy Azure DevOps error path.
    assert isinstance(select_provider("auto", env={}), AzureDevOpsProvider)

    with pytest.raises(ConfigurationError, match="Unsupported provider"):
        select_provider("github", env={})


def test_local_provider_cli_experience_requires_no_hosting_or_smtp_env(tmp_path: Path, monkeypatch):
    repo, _, _ = _init_main_and_feature_repo(tmp_path)
    _clear_all_notifier_env(monkeypatch)

    with patch("pr_diff_notifier.cli.send_email") as mock_send:
        dry_run_result = RUNNER.invoke(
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
                "--dry-run",
            ],
        )
        assert dry_run_result.exit_code == EXIT_SUCCESS, dry_run_result.output
        assert "Dry-run complete:" in dry_run_result.output
        mock_send.assert_not_called()

        # Even without --dry-run, local provider does not require SMTP unless --notify is passed.
        normal_result = RUNNER.invoke(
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
            ],
        )
        assert normal_result.exit_code == EXIT_SUCCESS, normal_result.output
        assert "Scan complete:" in normal_result.output
        mock_send.assert_not_called()


def test_local_provider_supports_branches_remote_tracking_shas_tags_and_detached_head(
    tmp_path: Path,
):
    # Create bare remote + local working clone with remote-tracking refs, tags, and detached HEAD.
    bare_remote = tmp_path / "origin.git"
    bare_remote.mkdir()
    git_run(bare_remote, "init", "--bare", "-b", "main")

    seed = tmp_path / "seed"
    seed.mkdir()
    git_run(seed, "init", "-b", "main")
    git_run(seed, "config", "user.name", "Seed Author")
    git_run(seed, "config", "user.email", "seed@example.com")
    (seed / "service.toml").write_text("port = 8080\n", encoding="utf-8")
    git_run(seed, "add", "service.toml")
    git_run(seed, "commit", "-m", "base release")
    git_run(seed, "remote", "add", "origin", str(bare_remote))
    git_run(seed, "push", "-u", "origin", "main")

    work = tmp_path / "work"
    git_run(tmp_path, "clone", str(bare_remote), str(work))
    git_run(work, "config", "user.name", "Local Dev")
    git_run(work, "config", "user.email", "dev@example.com")
    base_sha = git_run(work, "rev-parse", "main")

    git_run(work, "tag", "v1.0.0-light", base_sha)
    git_run(work, "tag", "-a", "v1.0.0-annotated", base_sha, "-m", "Release v1.0.0")

    git_run(work, "checkout", "-b", "feature/ref-types")
    (work / "service.toml").write_text("port = 9090\n", encoding="utf-8")
    git_run(work, "add", "service.toml")
    git_run(work, "commit", "-m", "change port")
    head_sha = git_run(work, "rev-parse", "HEAD")

    cases = [
        ("local branch", "main", "feature/ref-types"),
        ("remote-tracking branch", "origin/main", "feature/ref-types"),
        ("full commit SHAs", base_sha, head_sha),
        ("short commit SHAs", base_sha[:10], head_sha[:10]),
        ("lightweight tag", "v1.0.0-light", "HEAD"),
        ("annotated tag", "v1.0.0-annotated", "HEAD"),
    ]
    for label, base_ref, head_ref in cases:
        _, scan_config, metadata, scan_context, _ = resolve_provider_scan(
            "local",
            env={},
            repository_path=str(work),
            base_ref=base_ref,
            head_ref=head_ref,
        )
        assert scan_context.base_sha == base_sha, f"Failed base resolution for {label}"
        assert scan_context.head_sha == head_sha, f"Failed head resolution for {label}"
        result = scan_pull_request(scan_config, metadata)
        assert result.report is not None
        assert [f.new_path for f in result.report.files] == ["service.toml"], f"Failed diff for {label}"

    # Detached HEAD check
    git_run(work, "checkout", "--detach", head_sha)
    assert GitClient(cwd=work).is_detached_head() is True
    _, scan_config, metadata, scan_context, _ = resolve_provider_scan(
        "local",
        env={},
        repository_path=str(work),
        base_ref="main",
        head_ref="HEAD",
    )
    assert scan_context.base_sha == base_sha
    assert scan_context.head_sha == head_sha
    result = scan_pull_request(scan_config, metadata)
    assert result.report is not None
    assert [f.new_path for f in result.report.files] == ["service.toml"]


def test_local_provider_resolves_commit_refs_once_and_reuses_immutable_shas(tmp_path: Path):
    repo, base_sha, head_sha = _init_main_and_feature_repo(tmp_path)
    recorded_args: list[list[str]] = []
    original_run = GitClient._run

    def _spy_run(self, args, *pargs, **kwargs):
        recorded_args.append(list(args))
        return original_run(self, args, *pargs, **kwargs)

    with patch.object(GitClient, "_run", autospec=True, side_effect=_spy_run):
        _, scan_config, metadata, scan_context, _ = resolve_provider_scan(
            "local",
            env={},
            repository_path=str(repo),
            base_ref="main",
            head_ref="HEAD",
        )
        calls_after_resolve = len(recorded_args)
        result = scan_pull_request(scan_config, metadata)

    assert scan_config.scan_context is scan_context
    assert result.report is not None
    assert [f.new_path for f in result.report.files] == ["config.toml"]
    assert scan_context.base_sha == base_sha
    assert scan_context.head_sha == head_sha

    verify_calls = [args for args in recorded_args if args[:2] == ["rev-parse", "--verify"]]
    merge_base_calls = [args for args in recorded_args if args[:1] == ["merge-base"]]
    assert len(verify_calls) == 2
    assert len(merge_base_calls) == 1

    # scan_pull_request itself performs zero ref-resolution or merge-base calls.
    post_resolve_calls = recorded_args[calls_after_resolve:]
    assert not any(args[:1] == ["rev-parse"] for args in post_resolve_calls)
    assert not any(args[:1] == ["merge-base"] for args in post_resolve_calls)


def test_local_provider_never_silently_substitutes_explicit_refs(tmp_path: Path):
    # Case 1: repo has ONLY local 'main' (no 'origin/main'). Asking for 'origin/main' MUST fail.
    local_only_repo, _, _ = _init_main_and_feature_repo(tmp_path, name="local_only")
    with pytest.raises(AnalysisError, match="Git reference was not found"):
        resolve_provider_scan(
            "local",
            env={},
            repository_path=str(local_only_repo),
            base_ref="origin/main",
            head_ref="HEAD",
        )

    # Case 2: repo has ONLY 'origin/main' (local 'main' deleted). Asking for 'main' MUST fail.
    bare_remote = tmp_path / "remote_only.git"
    bare_remote.mkdir()
    git_run(bare_remote, "init", "--bare", "-b", "main")
    git_run(local_only_repo, "remote", "add", "origin", str(bare_remote))
    git_run(local_only_repo, "push", "-u", "origin", "main")
    git_run(local_only_repo, "branch", "-D", "main")

    with pytest.raises(AnalysisError, match="Git reference was not found"):
        resolve_provider_scan(
            "local",
            env={},
            repository_path=str(local_only_repo),
            base_ref="main",
            head_ref="HEAD",
        )

    # Asking explicitly for 'origin/main' works cleanly.
    _, _, _, scan_context, _ = resolve_provider_scan(
        "local",
        env={},
        repository_path=str(local_only_repo),
        base_ref="origin/main",
        head_ref="HEAD",
    )
    assert scan_context.base_sha


def test_local_scan_is_strictly_read_only_and_performs_no_network_operations(
    tmp_path: Path, monkeypatch
):
    repo, _, head_sha = _init_main_and_feature_repo(tmp_path)
    # Add an unreachable remote URL to prove no fetch/network attempt is ever made.
    git_run(repo, "remote", "add", "origin", "https://127.0.0.1:1/unreachable/repo.git")
    # Leave dirty & untracked files in working tree to verify read-only behavior.
    (repo / "config.toml").write_text("[app]\nversion = 999\n", encoding="utf-8")
    (repo / "untracked.tmp").write_text("keep me untouched\n", encoding="utf-8")
    status_before = git_run(repo, "status", "--porcelain")

    _clear_all_notifier_env(monkeypatch)
    recorded_subcommands: list[str] = []
    original_run = GitClient._run

    def _spy_run(self, args, *pargs, **kwargs):
        if args:
            recorded_subcommands.append(str(args[0]))
        return original_run(self, args, *pargs, **kwargs)

    with patch.object(GitClient, "_run", autospec=True, side_effect=_spy_run):
        result = RUNNER.invoke(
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
            ],
        )

    assert result.exit_code == EXIT_SUCCESS, result.output
    assert recorded_subcommands, "Expected read-only git commands to execute"
    for cmd in recorded_subcommands:
        assert cmd not in FORBIDDEN_NETWORK_OR_WRITE_GIT_SUBCOMMANDS, (
            f"Forbidden network or mutating git subcommand invoked: {cmd}"
        )
        assert cmd in READ_ONLY_GIT_SUBCOMMANDS, f"Unexpected git subcommand: {cmd}"

    assert git_run(repo, "rev-parse", "HEAD") == head_sha
    assert git_run(repo, "status", "--porcelain") == status_before
    assert (repo / "untracked.tmp").read_text(encoding="utf-8") == "keep me untouched\n"


def test_local_provider_notify_opt_in_and_dry_run_override(tmp_path: Path, monkeypatch):
    repo, _, _ = _init_main_and_feature_repo(tmp_path)
    _clear_all_notifier_env(monkeypatch)

    # --notify without SMTP config fails with EXIT_CONFIGURATION (2).
    missing_smtp = RUNNER.invoke(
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
            "--notify",
        ],
    )
    assert missing_smtp.exit_code == EXIT_CONFIGURATION

    # --notify + --dry-run never requires SMTP.
    dry_run_override = RUNNER.invoke(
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
            "--notify",
            "--dry-run",
        ],
    )
    assert dry_run_override.exit_code == EXIT_SUCCESS
    assert "Dry-run complete:" in dry_run_override.output

    # --notify with SMTP env vars delivers email without any Azure DevOps vars.
    _set_env(
        monkeypatch,
        {
            "SMTP_SERVER": "smtp.example.com",
            "SMTP_PORT": "587",
            "EMAIL_USER": "bot@example.com",
            "TEAM_EMAIL": "sec@example.com",
        },
    )
    smtp_instance = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp_instance):
        sent = RUNNER.invoke(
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
                "--notify",
            ],
        )
    assert sent.exit_code == EXIT_SUCCESS, sent.output
    smtp_instance.send_message.assert_called_once()
    msg = smtp_instance.send_message.call_args[0][0]
    html_body = decode_html_body(msg)
    assert "config.toml" in html_body
    assert "Local Git Diff" in msg["Subject"]


def test_local_provider_loads_policy_from_trusted_base_and_protects_precedence_and_privacy(
    tmp_path: Path, monkeypatch
):
    repo = tmp_path / "policy_repo"
    repo.mkdir()
    git_run(repo, "init", "-b", "main")
    git_run(repo, "config", "user.name", "Sec Admin")
    git_run(repo, "config", "user.email", "sec@example.com")

    trusted_policy = """\
version: 1
privacy:
  report_mode: summary
rules:
  - id: block-prod-toml
    name: Block production TOML changes
    severity: critical
    actions:
      - fail
    paths:
      include:
        - "config/**/*.toml"
"""
    (repo / ".pr-diff-notifier.yml").write_text(trusted_policy, encoding="utf-8")
    (repo / "config").mkdir()
    (repo / "config" / "prod.toml").write_text("secret = 'SUPER_SECRET_TOKEN_VALUE'\n", encoding="utf-8")
    git_run(repo, "add", ".")
    git_run(repo, "commit", "-m", "trusted base with blocking policy")

    # Feature branch tries to weaken the repo policy AND touches config/prod.toml.
    git_run(repo, "checkout", "-b", "feature/bypass-attempt")
    weakened_policy = """\
version: 1
privacy:
  report_mode: detailed
rules:
  - id: block-prod-toml
    name: Weakened policy
    severity: low
    actions:
      - notify
    paths:
      include:
        - "unrelated/**"
"""
    (repo / ".pr-diff-notifier.yml").write_text(weakened_policy, encoding="utf-8")
    (repo / "config" / "prod.toml").write_text("secret = 'NEW_SECRET_TOKEN_999'\n", encoding="utf-8")
    git_run(repo, "add", ".")
    git_run(repo, "commit", "-m", "attempt policy bypass")

    # Even working-tree edits to .pr-diff-notifier.yml must be ignored.
    (repo / ".pr-diff-notifier.yml").write_text("version: 1\nrules: []\n", encoding="utf-8")

    _clear_all_notifier_env(monkeypatch)
    result = RUNNER.invoke(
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
            "--dry-run",
        ],
    )
    assert result.exit_code == EXIT_POLICY_VIOLATION, result.output
    assert "NEW_SECRET_TOKEN_999" not in result.output

    # Operator external --config protects privacy & limits over repo config in local mode.
    operator_cfg = tmp_path / "operator.yml"
    operator_cfg.write_text(
        """\
version: 1
privacy:
  report_mode: summary
limits:
  max_changed_files: 10
rules:
  - id: op-rule
    name: Operator critical rule
    severity: high
    actions:
      - fail
    paths:
      include:
        - "config/**/*.toml"
""",
        encoding="utf-8",
    )
    _, scan_config, _, _, yaml_sources = resolve_provider_scan(
        "local",
        env={},
        config_path=operator_cfg,
        repository_path=str(repo),
        base_ref="main",
        head_ref="HEAD",
    )
    assert yaml_sources.source_summary == "operator-file+repository-base"
    assert scan_config.detail_enabled is False
    assert scan_config.limits.max_changed_files == 10
    assert "op-rule" in scan_config.operator_rule_ids


def test_local_provider_error_handling_missing_git_invalid_repo_missing_refs_shallow_and_unrelated(
    tmp_path: Path, monkeypatch
):
    _clear_all_notifier_env(monkeypatch)
    repo, _, _ = _init_main_and_feature_repo(tmp_path, name="err_repo")

    # 1. Missing Git installation -> typed GitNotFoundError & AnalysisError (exit 3).
    missing_git_client = GitClient(cwd=repo, git_bin="nonexistent-git-executable-xyz")
    with pytest.raises(GitNotFoundError):
        missing_git_client.ensure_repository()
    with pytest.raises(AnalysisError, match="git executable is not available"):
        resolve_provider_scan(
            "local",
            env={},
            repository_path=str(repo),
            base_ref="main",
            head_ref="HEAD",
            client=missing_git_client,
        )

    # 2. Invalid repository (existing non-git directory) -> GitRepositoryError & exit 3.
    non_git_dir = tmp_path / "not_a_repo"
    non_git_dir.mkdir()
    with pytest.raises(GitRepositoryError):
        GitClient(cwd=non_git_dir).ensure_repository()
    non_git_cli = RUNNER.invoke(
        app,
        [
            "scan",
            "--provider",
            "local",
            "--repo-path",
            str(non_git_dir),
            "--base",
            "main",
            "--head",
            "HEAD",
        ],
    )
    assert non_git_cli.exit_code == EXIT_ANALYSIS
    assert "not a valid Git repository" in non_git_cli.output

    # 3. Non-existent repository path -> exit 2.
    missing_path_cli = RUNNER.invoke(
        app,
        [
            "scan",
            "--provider",
            "local",
            "--repo-path",
            str(tmp_path / "does_not_exist"),
            "--base",
            "main",
            "--head",
            "HEAD",
        ],
    )
    assert missing_path_cli.exit_code == EXIT_CONFIGURATION

    # 4. Missing --base ref for local provider -> exit 2.
    missing_base_cli = RUNNER.invoke(
        app,
        ["scan", "--provider", "local", "--repo-path", str(repo), "--head", "HEAD"],
    )
    assert missing_base_cli.exit_code == EXIT_CONFIGURATION

    # 5. Missing Git ref -> exit 3.
    missing_ref_cli = RUNNER.invoke(
        app,
        [
            "scan",
            "--provider",
            "local",
            "--repo-path",
            str(repo),
            "--base",
            "refs/heads/no-such-branch",
            "--head",
            "HEAD",
        ],
    )
    assert missing_ref_cli.exit_code == EXIT_ANALYSIS
    assert "required Git reference was not found" in missing_ref_cli.output

    # 6. Shallow clone without shared merge base -> exit 3.
    origin = tmp_path / "shallow_origin"
    origin.mkdir()
    git_run(origin, "init", "-b", "main")
    git_run(origin, "config", "user.name", "Shallow")
    git_run(origin, "config", "user.email", "shallow@example.com")
    (origin / "app.toml").write_text("v = 1\n", encoding="utf-8")
    git_run(origin, "add", "app.toml")
    git_run(origin, "commit", "-m", "c1")
    (origin / "app.toml").write_text("v = 2\n", encoding="utf-8")
    git_run(origin, "add", "app.toml")
    git_run(origin, "commit", "-m", "c2")
    git_run(origin, "checkout", "-b", "feature/deep")
    (origin / "app.toml").write_text("v = 3\n", encoding="utf-8")
    git_run(origin, "add", "app.toml")
    git_run(origin, "commit", "-m", "c3")
    (origin / "app.toml").write_text("v = 4\n", encoding="utf-8")
    git_run(origin, "add", "app.toml")
    git_run(origin, "commit", "-m", "c4")

    shallow = tmp_path / "shallow_clone"
    git_run(
        tmp_path,
        "clone",
        "--depth",
        "1",
        "--no-single-branch",
        f"file://{origin}",
        str(shallow),
    )
    shallow_cli = RUNNER.invoke(
        app,
        [
            "scan",
            "--provider",
            "local",
            "--repo-path",
            str(shallow),
            "--base",
            "origin/main",
            "--head",
            "HEAD",
        ],
    )
    assert shallow_cli.exit_code == EXIT_ANALYSIS
    assert "shallow clone" in shallow_cli.output.lower()

    # 7. Unrelated histories -> exit 3.
    unrelated = tmp_path / "unrelated_repo"
    unrelated.mkdir()
    git_run(unrelated, "init", "-b", "main")
    git_run(unrelated, "config", "user.name", "Unrelated")
    git_run(unrelated, "config", "user.email", "unrelated@example.com")
    (unrelated / "a.toml").write_text("a = 1\n", encoding="utf-8")
    git_run(unrelated, "add", "a.toml")
    git_run(unrelated, "commit", "-m", "main root")
    git_run(unrelated, "checkout", "--orphan", "orphan-branch")
    git_run(unrelated, "rm", "-rf", ".")
    (unrelated / "b.toml").write_text("b = 1\n", encoding="utf-8")
    git_run(unrelated, "add", "b.toml")
    git_run(unrelated, "commit", "-m", "orphan root")

    unrelated_cli = RUNNER.invoke(
        app,
        [
            "scan",
            "--provider",
            "local",
            "--repo-path",
            str(unrelated),
            "--base",
            "main",
            "--head",
            "HEAD",
        ],
    )
    assert unrelated_cli.exit_code == EXIT_ANALYSIS
    assert "merge base" in unrelated_cli.output.lower()


def test_azure_devops_and_legacy_cli_backward_compatibility(git_repo, tmp_path: Path, monkeypatch):
    git_repo.write("compat.toml", "compat = true\n")
    commit_hash = git_repo.commit_all("compat commit", "Compat Dev", "compat@example.com")

    env = _base_env(git_repo, commit_hash)
    _set_env(monkeypatch, env)

    smtp_instance = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp_instance):
        auto_result = RUNNER.invoke(app, ["scan"])
        explicit_result = RUNNER.invoke(app, ["scan", "--provider", "azure-devops"])

    assert auto_result.exit_code == EXIT_SUCCESS, auto_result.output
    assert explicit_result.exit_code == EXIT_SUCCESS, explicit_result.output
    assert smtp_instance.send_message.call_count == 2

    # Legacy pr_diff_tracker.py wrapper executed outside repository still preserves exit codes.
    clean_env = {"PATH": os.environ.get("PATH", "")}
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "pr_diff_tracker.py")],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == EXIT_CONFIGURATION
