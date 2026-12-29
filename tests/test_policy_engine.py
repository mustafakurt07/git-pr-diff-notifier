from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from pr_diff_notifier.cli import app
from pr_diff_notifier.core.errors import (
    EXIT_ANALYSIS,
    EXIT_CONFIGURATION,
    EXIT_NOTIFICATION,
    EXIT_POLICY_VIOLATION,
    EXIT_SUCCESS,
    ConfigurationError,
)
from pr_diff_notifier.core.models import (
    FileChange,
    FileChangeStatus,
    LineChange,
)
from pr_diff_notifier.core.yaml_schema import (
    DEFAULT_CONFIG_FILENAME,
    RuleAction,
    RuleSeverity,
    parse_yaml_config,
)
from pr_diff_notifier.policies.engine import PolicyEngine
from tests.conftest import NOTIFIER_ENV_KEYS, decode_html_body
from tests.test_notifier_main import _base_env

RUNNER = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[1]


def _set_env(monkeypatch, values):
    for key in NOTIFIER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        if value is not None:
            monkeypatch.setenv(key, str(value))


def test_policies_package_is_pure_and_reporters_are_independent():
    policies_dir = REPO_ROOT / "src" / "pr_diff_notifier" / "policies"
    forbidden_for_policies = {
        "subprocess",
        "typer",
        "smtplib",
        "pr_diff_notifier.cli",
        "pr_diff_notifier.core.git_client",
        "pr_diff_notifier.providers",
        "pr_diff_notifier.notifications",
        "pr_diff_notifier.reporters",
    }
    for file_path in policies_dir.glob("*.py"):
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden_for_policies
            elif isinstance(node, ast.ImportFrom) and node.module:
                for blocked in forbidden_for_policies:
                    assert not (
                        node.module == blocked or node.module.startswith(blocked + ".")
                    ), f"{file_path.name} must not import {node.module}"

    reporters_dir = REPO_ROOT / "src" / "pr_diff_notifier" / "reporters"
    for file_path in reporters_dir.glob("*.py"):
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("pr_diff_notifier.policies")


def test_overlapping_rules_exclusions_status_filters_and_severity_aggregation():
    cfg = parse_yaml_config(
        """
version: 1
monitoring:
  exclude:
    - "**/generated/**"
rules:
  - id: low-warn-all
    name: General config warning
    severity: low
    actions: [warn]
    paths:
      include: ["config/**"]
    destinations: [team-a]
  - id: critical-notify-only
    name: Critical config alert
    severity: critical
    actions: [notify]
    paths:
      include: ["config/prod/**"]
      exclude: ["config/prod/docs/**"]
    destinations: [team-a, sec-team]
  - id: deleted-blocker
    name: Block deletion of production configs
    severity: medium
    statuses: [deleted]
    actions: [fail]
    paths:
      include: ["config/prod/**"]
    destinations: [sec-team]
notifications:
  destinations:
    - id: team-a
      type: email
      to: ["team-a@example.com"]
    - id: sec-team
      type: email
      to: ["sec@example.com"]
"""
    )
    engine = PolicyEngine.from_yaml_config(cfg)

    changes = (
        FileChange(
            path="config/prod/app.yml",
            status=FileChangeStatus.MODIFIED,
            old_path="config/prod/app.yml",
            new_path="config/prod/app.yml",
        ),
        FileChange(
            path="config/prod/docs/readme.yml",
            status=FileChangeStatus.MODIFIED,
        ),
        FileChange(
            path="config/prod/generated/out.yml",
            status=FileChangeStatus.DELETED,
            old_path="config/prod/generated/out.yml",
            new_path=None,
        ),
    )

    result = engine.evaluate(changes)
    # Only critical-notify-only + low-warn-all match app.yml; low-warn-all matches docs/readme.yml;
    # generated/out.yml is globally excluded; deleted-blocker does not match MODIFIED files.
    assert result.overall_severity is RuleSeverity.CRITICAL
    assert result.blocking is False  # critical + notify does NOT imply blocking
    assert result.highest_action is RuleAction.WARN
    assert [f.rule_id for f in result.findings] == [
        "critical-notify-only",
        "low-warn-all",
        "low-warn-all",
    ]

    # Deterministic output regardless of input order
    reversed_result = engine.evaluate(tuple(reversed(changes)))
    assert reversed_result == result

    # Routing groups and deduplicates destinations deterministically
    assert [r.destination_id for r in result.routes] == ["sec-team", "team-a"]
    team_a_route = next(r for r in result.routes if r.destination_id == "team-a")
    assert team_a_route.files == ("config/prod/app.yml", "config/prod/docs/readme.yml")
    assert len(team_a_route.findings) == 3

    # Severity separation: a LOW severity rule with FAIL still blocks!
    low_fail_cfg = parse_yaml_config(
        """
version: 1
rules:
  - id: low-blocker
    name: Low severity gate
    severity: low
    actions: [fail]
    paths:
      extensions: [toml]
"""
    )
    low_result = PolicyEngine.from_yaml_config(low_fail_cfg).evaluate(
        (FileChange(path="app.toml", status=FileChangeStatus.MODIFIED),)
    )
    assert low_result.overall_severity is RuleSeverity.LOW
    assert low_result.blocking is True
    decision = PolicyEngine.decide(low_result, has_monitored_changes=True)
    assert decision.exit_code == EXIT_POLICY_VIOLATION


def test_rename_and_copy_evaluate_both_paths_without_duplicate_findings():
    cfg = parse_yaml_config(
        """
version: 1
rules:
  - id: sensitive-paths
    name: Sensitive config rule
    severity: high
    actions: [fail]
    statuses: [renamed, copied]
    paths:
      include: ["security/**"]
"""
    )
    engine = PolicyEngine.from_yaml_config(cfg)

    both_match = FileChange(
        path="security/new.yml",
        status=FileChangeStatus.RENAMED,
        old_path="security/old.yml",
        new_path="security/new.yml",
        similarity=100,
    )
    only_old_matches = FileChange(
        path="misc/moved.yml",
        status=FileChangeStatus.RENAMED,
        old_path="security/moved.yml",
        new_path="misc/moved.yml",
        similarity=100,
    )
    copied_in = FileChange(
        path="security/copied.yml",
        status=FileChangeStatus.COPIED,
        old_path="templates/base.yml",
        new_path="security/copied.yml",
        similarity=100,
    )

    result = engine.evaluate((both_match, only_old_matches, copied_in))
    assert len(result.findings) == 3  # No duplicate when both old & new match
    by_path = {f.file_path: f for f in result.findings}
    assert by_path["security/new.yml"].matched_paths == ("security/old.yml", "security/new.yml")
    assert by_path["misc/moved.yml"].matched_paths == ("security/moved.yml",)
    assert by_path["security/copied.yml"].matched_paths == ("security/copied.yml",)
    assert result.blocking is True


def test_unsupported_rule_conditions_and_statuses_are_rejected():
    with pytest.raises(ConfigurationError, match="Unsupported file status"):
        parse_yaml_config(
            """
version: 1
rules:
  - id: bad-status
    name: Bad status
    statuses: [unmerged]
    paths:
      extensions: [toml]
"""
        )

    with pytest.raises(ConfigurationError, match="custom_expr"):
        parse_yaml_config(
            """
version: 1
rules:
  - id: bad-cond
    name: Bad condition
    conditions:
      custom_expr: "lines > 5"
    paths:
      extensions: [toml]
"""
        )


def test_integration_deletion_rename_copy_and_binary_violations_and_html_report(
    git_repo, monkeypatch
):
    git_repo.write(
        DEFAULT_CONFIG_FILENAME,
        """
version: 1
rules:
  - id: block-config-deletion
    name: Disallow deleting security configs
    severity: critical
    statuses: [deleted]
    actions: [fail]
    paths:
      include: ["security/**"]
    destinations: [sec-email]
  - id: warn-binary-files
    name: Flag binary artifacts in build-logic
    severity: high
    conditions:
      binary_only: true
    actions: [warn]
    paths:
      include: ["build-logic/**"]
    destinations: [platform-email]
  - id: track-rename-copy
    name: Track renamed or copied Gradle files
    severity: medium
    statuses: [renamed, copied]
    actions: [notify]
    paths:
      extensions: [toml]
    destinations: [platform-email]
notifications:
  destinations:
    - id: sec-email
      type: email
      to: ["sec@example.com"]
    - id: platform-email
      type: email
      to: ["platform@example.com"]
privacy:
  report_mode: summary
  redact_secrets: true
""",
    )
    git_repo.write("security/policy.yml", "secret_key = 'do-not-leak'\n")
    (git_repo.path / "build-logic/tool.bin").parent.mkdir(parents=True, exist_ok=True)
    (git_repo.path / "build-logic/tool.bin").write_bytes(b"\x00\x01\x02old")
    git_repo.write("libs.toml", "a = 1\nb = 2\nc = 3\n")
    git_repo.write("base.toml", "k1 = 1\nk2 = 2\nk3 = 3\n")
    git_repo.commit_all("trusted base", "Maintainer", "maint@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/policy-triggers")
    git_repo.delete("security/policy.yml")
    (git_repo.path / "build-logic/tool.bin").write_bytes(b"\x00\x01\x02new")
    git_repo.run("mv", "libs.toml", "libs_renamed.toml")
    git_repo.write("base_copy.toml", "k1 = 1\nk2 = 2\nk3 = 3\n")
    commit = git_repo.commit_all("trigger policies", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/policy-triggers"
    _set_env(monkeypatch, env)

    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        result = RUNNER.invoke(app, ["scan"])

    assert result.exit_code == EXIT_POLICY_VIOLATION
    smtp.send_message.assert_called_once()
    body = decode_html_body(smtp.send_message.call_args[0][0])

    assert "Policy Evaluation" in body
    assert "<b>Overall Severity:</b> critical" in body
    assert "<b>Enforcement:</b> BLOCKING" in body
    assert "block-config-deletion" in body
    assert "warn-binary-files" in body
    assert "track-rename-copy" in body
    assert "platform-email" in body and "sec-email" in body
    # Privacy-first default: no raw source lines, secrets, or authors
    assert "do-not-leak" not in body
    assert "Dev Author" not in body


def test_notification_failure_never_hides_blocking_policy_violation(
    git_repo, monkeypatch
):
    git_repo.write(
        DEFAULT_CONFIG_FILENAME,
        """
version: 1
rules:
  - id: block-auth
    name: Block auth edits
    severity: critical
    actions: [fail]
    paths:
      include: ["auth/**"]
""",
    )
    git_repo.write("auth/login.py", "ok = True\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/auth")
    git_repo.write("auth/login.py", "ok = False\n")
    commit = git_repo.commit_all("edit auth", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/auth"
    _set_env(monkeypatch, env)

    # Combined failure: blocking policy violation + SMTP outage -> exit 1 (NOT exit 4!)
    with patch(
        "pr_diff_notifier.notifications.email.smtplib.SMTP",
        side_effect=OSError("smtp offline"),
    ):
        blocking_res = RUNNER.invoke(app, ["scan"])
    assert blocking_res.exit_code == EXIT_POLICY_VIOLATION
    assert "Blocking policy violation" in blocking_res.output

    # Failed/incomplete scan (missing base branch) -> exit 3 (NEVER exit 0 or 1!)
    env_bad_ref = dict(env)
    env_bad_ref["SYSTEM_PULLREQUEST_TARGETBRANCH"] = "refs/heads/no-such-branch"
    _set_env(monkeypatch, env_bad_ref)
    failed_scan = RUNNER.invoke(app, ["scan"])
    assert failed_scan.exit_code == EXIT_ANALYSIS


def test_dry_run_evaluates_policies_without_smtp_and_enforces_exit_codes(
    git_repo, monkeypatch
):
    git_repo.write(
        DEFAULT_CONFIG_FILENAME,
        """
version: 1
rules:
  - id: warn-docs
    name: Warn on config docs
    severity: medium
    actions: [warn]
    paths:
      include: ["config/**"]
  - id: block-secrets
    name: Block security changes
    severity: critical
    actions: [fail]
    paths:
      include: ["security/**"]
""",
    )
    git_repo.write("config/a.yml", "v = 1\n")
    git_repo.write("security/key.yml", "k = 'top-secret'\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    # Non-blocking branch with NO SMTP env vars configured
    git_repo.start_branch("feature/non-blocking")
    git_repo.write("config/a.yml", "v = 2\n")
    nb_commit = git_repo.commit_all("edit config", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    env_no_smtp = {
        "BUILD_REPOSITORY_LOCALPATH": str(git_repo.path),
        "BUILD_SOURCEVERSION": nb_commit,
        "SYSTEM_PULLREQUEST_TARGETBRANCH": "refs/heads/development",
        "SYSTEM_PULLREQUEST_SOURCEBRANCH": "refs/heads/feature/non-blocking",
    }
    _set_env(monkeypatch, env_no_smtp)
    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        nb_res = RUNNER.invoke(app, ["scan", "--dry-run"])
    assert nb_res.exit_code == EXIT_SUCCESS
    assert "Dry-run complete:" in nb_res.output
    assert "warn-docs" in nb_res.output
    smtp.send_message.assert_not_called()

    # Blocking branch with --dry-run still returns exit 1 and never leaks source/secrets
    git_repo.checkout("development")
    git_repo.start_branch("feature/blocking")
    git_repo.write("security/key.yml", "k = 'leaked-value'\n")
    b_commit = git_repo.commit_all("edit key", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    env_no_smtp["BUILD_SOURCEVERSION"] = b_commit
    env_no_smtp["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/blocking"
    _set_env(monkeypatch, env_no_smtp)
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        b_res = RUNNER.invoke(app, ["scan", "--dry-run"])
    assert b_res.exit_code == EXIT_POLICY_VIOLATION
    assert "block-secrets" in b_res.output
    assert "leaked-value" not in b_res.output
    assert "Dev Author" not in b_res.output
    smtp.send_message.assert_not_called()


def test_policy_bypass_attempts_via_pr_head_and_repo_override_are_blocked(
    git_repo, tmp_path, monkeypatch
):
    # Repo base attempts to disable operator rule and exclude payments/**
    git_repo.write(
        DEFAULT_CONFIG_FILENAME,
        """
version: 1
monitoring:
  exclude:
    - "payments/**"
rules:
  - id: operator-payment-gate
    name: Attempted weakening
    enabled: false
    severity: low
    actions: [notify]
    paths:
      include: ["payments/**"]
""",
    )
    git_repo.write("payments/transfer.py", "limit = 100\n")
    git_repo.commit_all("base with repo override attempt", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    # PR head also deletes rules and adds exclusions
    git_repo.start_branch("feature/bypass")
    git_repo.write(DEFAULT_CONFIG_FILENAME, "version: 1\n")
    git_repo.write("payments/transfer.py", "limit = 999999\n")
    commit = git_repo.commit_all("attempt policy bypass", "Attacker", "attacker@example.com")
    git_repo.fetch_origin()

    operator_file = tmp_path / "operator-policy.yml"
    operator_file.write_text(
        """
version: 1
rules:
  - id: operator-payment-gate
    name: Mandatory payment control
    severity: critical
    actions: [fail]
    paths:
      include: ["payments/**"]
""",
        encoding="utf-8",
    )

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/bypass"
    _set_env(monkeypatch, env)

    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        res = RUNNER.invoke(app, ["scan", "--config", str(operator_file), "--dry-run"])

    assert res.exit_code == EXIT_POLICY_VIOLATION
    assert "operator-payment-gate" in res.output


def test_backward_compatibility_without_policy_configuration(git_repo, monkeypatch):
    git_repo.write("config.toml", "a = 1\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/legacy-no-policy")
    git_repo.write("config.toml", "a = 2\n")
    commit = git_repo.commit_all("edit", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/legacy-no-policy"
    _set_env(monkeypatch, env)

    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        res = RUNNER.invoke(app, ["scan"])

    assert res.exit_code == EXIT_SUCCESS
    smtp.send_message.assert_called_once()
    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "config.toml" in body
    assert "Policy Evaluation" not in body
