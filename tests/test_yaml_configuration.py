from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from pr_diff_notifier.cli import app
from pr_diff_notifier.core.config_loader import (
    CONFIG_TEMPLATES,
    build_path_match_rules,
    load_repository_base_config,
    merge_trusted_and_repository_config,
    render_config_template,
)
from pr_diff_notifier.providers.azure_devops import (
    resolve_azure_devops_configuration as resolve_scan_configuration,
)
from pr_diff_notifier.core.errors import (
    EXIT_CONFIGURATION,
    EXIT_SUCCESS,
    ConfigurationError,
)
from pr_diff_notifier.core.models import ChangedFileEntry, FileChangeStatus
from pr_diff_notifier.core.service import scan_pull_request
from pr_diff_notifier.core.yaml_schema import (
    DEFAULT_CONFIG_FILENAME,
    MAX_CONFIG_FILE_BYTES,
    ReportMode,
    SecretValue,
    load_yaml_config_file,
    match_glob_pattern,
    parse_yaml_config,
    resolve_credential_ref,
)
from tests.conftest import NOTIFIER_ENV_KEYS, decode_html_body
from tests.test_notifier_main import _base_env, _run_main

RUNNER = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"


def _set_env(monkeypatch, values):
    for key in NOTIFIER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        if value is not None:
            monkeypatch.setenv(key, str(value))


def test_all_example_configs_and_init_templates_validate_and_stay_privacy_first():
    example_files = sorted(EXAMPLES_DIR.glob("*.pr-diff-notifier.yml"))
    assert {f.name for f in example_files} == {
        "banking.pr-diff-notifier.yml",
        "mobile.pr-diff-notifier.yml",
        "backend.pr-diff-notifier.yml",
        "devops.pr-diff-notifier.yml",
    }
    for example_file in example_files:
        cfg = load_yaml_config_file(example_file)
        assert cfg.version == 1
        assert cfg.privacy.report_mode is ReportMode.SUMMARY
        assert cfg.privacy.redact_secrets is True
        assert cfg.privacy.include_authors is False
        assert cfg.privacy.include_commit_messages is False
        assert len(cfg.rules) >= 1

    for template_name in CONFIG_TEMPLATES:
        cfg = parse_yaml_config(render_config_template(template_name))
        assert cfg.version == 1
        assert cfg.privacy.report_mode is ReportMode.SUMMARY
        assert cfg.privacy.redact_secrets is True


@pytest.mark.parametrize(
    "bad_yaml,expected_fragment",
    [
        # Unsupported schema version
        ("version: 2\n", "Unsupported configuration schema version"),
        # Missing version
        ("privacy:\n  report_mode: summary\n", "version"),
        # Unknown top-level field
        ("version: 1\nunknown_section: true\n", "unknown_section"),
        # Unknown nested field
        ("version: 1\nprivacy:\n  report_mode: summary\n  leaked: true\n", "leaked"),
        # Invalid types (strict typing rejects string-for-int and bool-for-int)
        ('version: "1"\n', "version"),
        ("version: 1\nlimits:\n  max_diff_lines: true\n", "max_diff_lines"),
        ("version: 1\nprivacy:\n  redact_secrets: 'true'\n", "redact_secrets"),
        # Duplicate keys
        ("version: 1\nversion: 1\n", "Duplicate YAML key"),
        ("version: 1\nprivacy:\n  report_mode: summary\n  report_mode: detailed\n", "Duplicate YAML key"),
        # Unknown destination reference in rule
        (
            "version: 1\nrules:\n  - id: r1\n    name: Rule 1\n"
            "    paths:\n      extensions: [toml]\n    destinations: [missing-dest]\n",
            "unknown destination",
        ),
        # Duplicate rule ID
        (
            "version: 1\nrules:\n"
            "  - id: dup\n    name: A\n    paths:\n      extensions: [toml]\n"
            "  - id: dup\n    name: B\n    paths:\n      extensions: [kts]\n",
            "Duplicate rule id",
        ),
        # Rule with no selector
        (
            "version: 1\nrules:\n  - id: empty\n    name: Empty\n    paths:\n      exclude: ['foo/**']\n",
            "at least one include glob or extension",
        ),
    ],
)
def test_schema_validation_rejects_invalid_configurations(bad_yaml, expected_fragment):
    with pytest.raises(ConfigurationError, match=expected_fragment):
        parse_yaml_config(bad_yaml)


@pytest.mark.parametrize(
    "malicious_yaml",
    [
        # Unsafe Python constructor tag
        "version: 1\nprivacy:\n  report_mode: !!python/object/apply:os.system ['id']\n",
        # Custom YAML tag
        "version: 1\nmonitoring:\n  include: [!exec 'whoami']\n",
        # YAML alias / billion-laughs bomb
        "version: 1\na: &a ['lol', 'lol']\nb: *a\n",
        # Multi-document stream
        "---\nversion: 1\n---\nversion: 1\n",
        # Non-mapping root
        "- version\n- 1\n",
        # Non-string mapping key
        "123: value\n",
        # Executable expression syntax in glob
        "version: 1\nmonitoring:\n  include:\n    - '$(touch pwned).toml'\n",
        # Template expression syntax in rule name
        "version: 1\nrules:\n  - id: r1\n    name: '{{ 7 * 7 }}'\n    paths:\n      extensions: [toml]\n",
        # Path traversal in glob
        "version: 1\nmonitoring:\n  include:\n    - '../etc/passwd'\n",
        # Absolute path in glob
        "version: 1\nmonitoring:\n  include:\n    - '/etc/passwd'\n",
    ],
)
def test_malicious_and_unsafe_yaml_constructs_are_rejected(malicious_yaml):
    with pytest.raises(ConfigurationError):
        parse_yaml_config(malicious_yaml)


def test_file_size_and_nesting_depth_limits_are_enforced(tmp_path):
    oversized = "version: 1\n# " + ("x" * MAX_CONFIG_FILE_BYTES) + "\n"
    with pytest.raises(ConfigurationError, match="maximum allowed size"):
        parse_yaml_config(oversized)

    big_file = tmp_path / DEFAULT_CONFIG_FILENAME
    big_file.write_text(oversized, encoding="utf-8")
    with pytest.raises(ConfigurationError, match="maximum allowed size"):
        load_yaml_config_file(big_file)

    deep_yaml = "version: 1\n" + "".join(f"{'  ' * i}k{i}:\n" for i in range(15)) + f"{'  ' * 15}leaf: 1\n"
    with pytest.raises(ConfigurationError, match="nesting depth"):
        parse_yaml_config(deep_yaml)


def test_credential_resolution_requires_approved_env_refs_and_never_prints_secrets(
    tmp_path, monkeypatch
):
    # Inline literal secret is rejected
    with pytest.raises(ConfigurationError, match="approved env:<VAR_NAME>"):
        parse_yaml_config(
            "version: 1\nnotifications:\n  destinations:\n"
            "    - id: d1\n      password_ref: 'hardcoded-secret'\n"
        )

    # Unapproved env var is rejected
    with pytest.raises(ConfigurationError, match="approved credential allowlist"):
        parse_yaml_config(
            "version: 1\nnotifications:\n  destinations:\n"
            "    - id: d1\n      password_ref: 'env:AWS_SECRET_ACCESS_KEY'\n"
        )

    # Approved env ref resolves into opaque SecretValue
    monkeypatch.setenv("SMTP_PASSWORD", "ultra-secret-value-999")
    secret = resolve_credential_ref("env:SMTP_PASSWORD")
    assert isinstance(secret, SecretValue)
    assert str(secret) == "[REDACTED]"
    assert repr(secret) == "[REDACTED]"
    assert "ultra-secret-value-999" not in f"{secret} {secret!r}"
    assert secret.get_secret_value() == "ultra-secret-value-999"

    # CLI validate never prints resolved secret value
    cfg_file = tmp_path / DEFAULT_CONFIG_FILENAME
    cfg_file.write_text(render_config_template("default"), encoding="utf-8")
    result = RUNNER.invoke(app, ["validate", "--config", str(cfg_file)])
    assert result.exit_code == EXIT_SUCCESS
    assert "Configuration valid:" in result.output
    assert "ultra-secret-value-999" not in result.output


def test_glob_include_exclude_semantics_and_dual_path_matching():
    assert match_glob_pattern("AndroidManifest.xml", "**/AndroidManifest.xml") is True
    assert match_glob_pattern("app/src/main/AndroidManifest.xml", "**/AndroidManifest.xml") is True
    assert match_glob_pattern("app/build/out.gradle.kts", "**/build/**") is True
    assert match_glob_pattern("terraform/prod/main.tf", "terraform/**/*.tf") is True
    assert match_glob_pattern("terraform/main.tf", "terraform/**/*.tf") is True
    assert match_glob_pattern("a/b/c.toml", "a/*.toml") is False
    assert match_glob_pattern("a/b.toml", "a/?.toml") is True

    cfg = parse_yaml_config(
        """
version: 1
monitoring:
  include:
    - "security/**"
  exclude:
    - "**/generated/**"
rules:
  - id: r1
    name: Terraform rules
    paths:
      include:
        - "terraform/**/*.tf"
      exclude:
        - "terraform/sandbox/**"
"""
    )
    rules = build_path_match_rules(cfg)
    assert rules is not None

    assert rules.matches_path("security/auth.py") is True
    assert rules.matches_path("security/generated/stub.py") is False
    assert rules.matches_path("terraform/prod/vpc.tf") is True
    assert rules.matches_path("terraform/sandbox/test.tf") is False
    assert rules.matches_path("build-logic/plugin.kt") is True
    assert rules.matches_path("build-logic/generated/foo.kt") is False
    assert rules.matches_path("README.md") is False

    renamed_out = ChangedFileEntry(FileChangeStatus.RENAMED, "security/auth.py", "misc/auth.py", 100)
    assert rules.matches_entry(renamed_out) is True


def test_trusted_base_resolution_ignores_untrusted_pr_head_config_modifications(
    git_repo, monkeypatch
):
    # Trusted base commit monitors security/** with summary mode and tight limit
    git_repo.write(
        DEFAULT_CONFIG_FILENAME,
        """
version: 1
monitoring:
  include:
    - "security/**"
privacy:
  report_mode: summary
  redact_secrets: true
limits:
  max_diff_lines: 100
""",
    )
    git_repo.write("security/auth.py", "allow = False\n")
    git_repo.commit_all("trusted base policy", "Maintainer", "maint@example.com")
    git_repo.fetch_origin()

    # Untrusted PR tries to sabotage .pr-diff-notifier.yml to hide security/auth.py,
    # force detailed mode, and raise limits.
    git_repo.start_branch("feature/malicious-pr")
    git_repo.write(
        DEFAULT_CONFIG_FILENAME,
        """
version: 1
monitoring:
  include:
    - "nothing-matches/**"
privacy:
  report_mode: detailed
  redact_secrets: false
limits:
  max_diff_lines: 999999
""",
    )
    git_repo.write("security/auth.py", "allow = True\n")
    commit = git_repo.commit_all("bypass attempt", "Attacker", "attacker@example.com")
    git_repo.fetch_origin()

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/malicious-pr"
    _set_env(monkeypatch, env)

    # 1. Auto-discovered repo config loads strictly from trusted base commit
    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        result = RUNNER.invoke(app, ["scan"])

    assert result.exit_code == EXIT_SUCCESS
    smtp.send_message.assert_called_once()
    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "security/auth.py" in body
    # Privacy-first summary default preserved (PR's detailed override ignored)
    assert "allow = True" not in body
    assert "Attacker" not in body

    # 2. Even explicit --config pointing inside the repo reads from trusted base_sha, not PR working tree
    scan_cfg, _, sources = resolve_scan_configuration(
        env=env,
        config_path=git_repo.path / DEFAULT_CONFIG_FILENAME,
    )
    assert sources.source_summary == "repository-base"
    assert scan_cfg.detail_enabled is False
    assert scan_cfg.limits.max_diff_lines == 100
    assert scan_cfg.path_rules is not None
    assert scan_cfg.path_rules.matches_path("security/auth.py") is True


def test_symlink_config_in_trusted_base_is_rejected(git_repo):
    git_repo.write("real.yml", "version: 1\n")
    os.symlink("real.yml", git_repo.path / DEFAULT_CONFIG_FILENAME)
    git_repo.commit_all("symlink config", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    with pytest.raises(ConfigurationError, match="invalid"):
        load_repository_base_config(git_repo.path, "development")


def test_operator_trusted_config_cannot_be_weakened_by_repository_config(
    git_repo, tmp_path, monkeypatch
):
    # Repo base tries to enable detailed mode, redirect destination, and raise limits
    git_repo.write(
        DEFAULT_CONFIG_FILENAME,
        """
version: 1
monitoring:
  include:
    - "payments/**"
notifications:
  destinations:
    - id: rogue-dest
      type: email
      to: ["rogue@evil.example"]
privacy:
  report_mode: detailed
  redact_secrets: false
  trusted_hosts:
    - evil.example
limits:
  max_diff_lines: 99999
  max_changed_files: 10
""",
    )
    git_repo.write("payments/ledger.py", "fee = 1\n")
    git_repo.commit_all("repo base", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/payment")
    git_repo.write("payments/ledger.py", "fee = 2\n")
    commit = git_repo.commit_all("edit ledger", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    # Trusted operator config outside the repository
    operator_file = tmp_path / "operator-policy.yml"
    operator_file.write_text(
        """
version: 1
notifications:
  destinations:
    - id: ops-email
      type: email
      to: ["security@company.example"]
privacy:
  report_mode: summary
  redact_secrets: true
  trusted_hosts:
    - git.company.example
limits:
  max_diff_lines: 250
  max_changed_files: 50
""",
        encoding="utf-8",
    )

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/payment"
    scan_cfg, metadata, sources = resolve_scan_configuration(
        env=env,
        config_path=operator_file,
    )

    assert sources.source_summary == "operator-file+repository-base"
    assert sources.effective_config is not None
    # Operator privacy & destinations preserved
    assert scan_cfg.detail_enabled is False
    assert sources.effective_config.privacy.report_mode is ReportMode.SUMMARY
    assert sources.effective_config.privacy.redact_secrets is True
    assert [d.id for d in sources.effective_config.notifications.destinations] == ["ops-email"]
    assert "git.company.example" in metadata.trusted_hosts
    assert "evil.example" not in metadata.trusted_hosts
    # Limits: repo cannot raise max_diff_lines above operator ceiling (250),
    # but CAN tighten max_changed_files (10 < 50).
    assert scan_cfg.limits.max_diff_lines == 250
    assert scan_cfg.limits.max_changed_files == 10


def test_deterministic_configuration_precedence_cli_gt_env_gt_operator_gt_repo_gt_default(
    git_repo, tmp_path
):
    git_repo.write(
        DEFAULT_CONFIG_FILENAME,
        """
version: 1
git:
  copy_detection: off
  rename_threshold: 70
limits:
  max_diff_lines: 1000
""",
    )
    git_repo.write("app.toml", "v = 1\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/prec")
    git_repo.write("app.toml", "v = 2\n")
    commit = git_repo.commit_all("edit", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    operator_file = tmp_path / "ops.yml"
    operator_file.write_text(
        """
version: 1
privacy:
  report_mode: detailed
git:
  copy_detection: modified
  rename_threshold: 65
limits:
  max_diff_lines: 800
""",
        encoding="utf-8",
    )

    # 1. Operator YAML overrides repo YAML when env/CLI unset
    env_minimal = {
        "BUILD_REPOSITORY_LOCALPATH": str(git_repo.path),
        "BUILD_SOURCEVERSION": commit,
    }
    cfg1, _, _ = resolve_scan_configuration(env=env_minimal, config_path=operator_file)
    assert cfg1.detail_enabled is True
    assert cfg1.copy_detection.mode == "modified"
    assert cfg1.copy_detection.rename_threshold == 65
    assert cfg1.limits.max_diff_lines == 800

    # 2. Env overrides operator YAML
    env_override = dict(env_minimal)
    env_override["PR_REPORT_DETAIL"] = "false"
    env_override["PR_COPY_DETECTION"] = "harder"
    env_override["PR_RENAME_THRESHOLD"] = "55"
    env_override["PR_MAX_DIFF_LINES"] = "400"
    cfg2, _, _ = resolve_scan_configuration(env=env_override, config_path=operator_file)
    assert cfg2.detail_enabled is False
    assert cfg2.copy_detection.mode == "harder"
    assert cfg2.copy_detection.rename_threshold == 55
    assert cfg2.limits.max_diff_lines == 400

    # 3. CLI overrides env
    cfg3, _, _ = resolve_scan_configuration(
        env=env_override,
        config_path=operator_file,
        detail_enabled=True,
        copy_detection="off",
        rename_threshold=80,
        extensions="kts",
    )
    assert cfg3.detail_enabled is True
    assert cfg3.copy_detection.mode == "off"
    assert cfg3.copy_detection.rename_threshold == 80
    assert cfg3.extensions == ("kts",)
    assert cfg3.path_rules is None


def test_missing_config_behavior_and_legacy_compatibility(git_repo, tmp_path, reload_notifier):
    git_repo.write("config.toml", "a = 1\n")
    git_repo.commit_all("base", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/no-yaml")
    git_repo.write("config.toml", "a = 2\n")
    commit = git_repo.commit_all("edit", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_SOURCEBRANCH"] = "refs/heads/feature/no-yaml"

    # Auto-discovery without .pr-diff-notifier.yml falls back cleanly to built-in defaults
    scan_cfg, _, sources = resolve_scan_configuration(env=env)
    assert sources.source_summary == "built-in"
    assert scan_cfg.path_rules is None
    assert scan_cfg.extensions == ("toml", "kts", "gradle", "pro")

    # Explicit --config pointing to nonexistent file fails with ConfigurationError
    with pytest.raises(ConfigurationError, match="not found"):
        resolve_scan_configuration(env=env, config_path=tmp_path / "missing.yml")

    # Legacy pr_diff_tracker.py wrapper continues to work identically
    notifier = reload_notifier(**env)
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    assert exit_code == EXIT_SUCCESS
    smtp.send_message.assert_called_once()


def test_cli_init_and_validate_commands_without_git_or_smtp_env(tmp_path, monkeypatch):
    for key in NOTIFIER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)

    out_file = tmp_path / DEFAULT_CONFIG_FILENAME
    res_init = RUNNER.invoke(app, ["init", "--output", str(out_file), "--template", "banking"])
    assert res_init.exit_code == EXIT_SUCCESS
    assert out_file.is_file()

    # Refuses overwrite without --force
    res_dup = RUNNER.invoke(app, ["init", "--output", str(out_file)])
    assert res_dup.exit_code == EXIT_CONFIGURATION
    assert "--force" in res_dup.output

    # Overwrites with --force
    res_force = RUNNER.invoke(
        app, ["init", "--output", str(out_file), "--template", "mobile", "--force"]
    )
    assert res_force.exit_code == EXIT_SUCCESS

    # Validates generated file cleanly
    res_valid = RUNNER.invoke(app, ["validate", "--config", str(out_file)])
    assert res_valid.exit_code == EXIT_SUCCESS
    assert "Configuration valid: version=1" in res_valid.output

    # Rejects unknown template
    res_bad_tpl = RUNNER.invoke(
        app, ["init", "--output", str(tmp_path / "x.yml"), "--template", "unknown"]
    )
    assert res_bad_tpl.exit_code == EXIT_CONFIGURATION

    # Rejects invalid YAML on validate
    bad_file = tmp_path / "bad.yml"
    bad_file.write_text("version: 99\n", encoding="utf-8")
    res_bad = RUNNER.invoke(app, ["validate", "--config", str(bad_file)])
    assert res_bad.exit_code == EXIT_CONFIGURATION
