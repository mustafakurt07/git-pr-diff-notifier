from __future__ import annotations

import ast
import importlib
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

import pr_diff_notifier
from pr_diff_notifier._version import __version__
from pr_diff_notifier.cli import app
from pr_diff_notifier.core.errors import (
    EXIT_ANALYSIS,
    EXIT_CONFIGURATION,
    EXIT_NOTIFICATION,
    EXIT_SUCCESS,
    RenderingError,
)
from pr_diff_notifier.notifications.email import send_email
from tests.conftest import NOTIFIER_ENV_KEYS, decode_html_body
from tests.test_notifier_main import _base_env, _prepare_toml_change

RUNNER = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[1]


def _clear_notifier_env(monkeypatch):
    for key in NOTIFIER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _set_env(monkeypatch, values):
    _clear_notifier_env(monkeypatch)
    for key, value in values.items():
        if value is not None:
            monkeypatch.setenv(key, str(value))


def test_central_version_source_and_pyproject_metadata():
    assert pr_diff_notifier.__version__ == __version__
    assert isinstance(__version__, str) and __version__.strip() != ""

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["name"] == "pr-diff-notifier"
    assert project["requires-python"] == ">=3.11"
    assert project["license"] == "MIT"
    assert project["scripts"]["pr-diff-notifier"] == "pr_diff_notifier.cli:main"
    assert pyproject["tool"]["hatch"]["version"]["path"] == "src/pr_diff_notifier/_version.py"


def test_package_modules_import_without_circular_dependencies():
    module_names = (
        "pr_diff_notifier",
        "pr_diff_notifier._version",
        "pr_diff_notifier.cli",
        "pr_diff_notifier.core",
        "pr_diff_notifier.core.attribution",
        "pr_diff_notifier.core.config",
        "pr_diff_notifier.core.config_loader",
        "pr_diff_notifier.core.diff_analysis",
        "pr_diff_notifier.core.errors",
        "pr_diff_notifier.core.git_client",
        "pr_diff_notifier.core.models",
        "pr_diff_notifier.core.scan_context",
        "pr_diff_notifier.core.service",
        "pr_diff_notifier.core.yaml_schema",
        "pr_diff_notifier.policies",
        "pr_diff_notifier.policies.engine",
        "pr_diff_notifier.policies.models",
        "pr_diff_notifier.providers",
        "pr_diff_notifier.providers.azure_devops",
        "pr_diff_notifier.providers.base",
        "pr_diff_notifier.providers.local",
        "pr_diff_notifier.providers.registry",
        "pr_diff_notifier.reporters",
        "pr_diff_notifier.reporters.html_report",
        "pr_diff_notifier.notifications",
        "pr_diff_notifier.notifications.email",
        "pr_diff_notifier.security",
        "pr_diff_notifier.security.privacy",
        "pr_diff_notifier.security.sanitized_log",
    )
    for name in module_names:
        module = importlib.import_module(name)
        assert module is not None


def test_core_business_logic_is_decoupled_from_cli_and_integrations():
    core_dir = REPO_ROOT / "src" / "pr_diff_notifier" / "core"
    forbidden = {
        "typer",
        "smtplib",
        "pr_diff_notifier.cli",
        "pr_diff_notifier.providers",
        "pr_diff_notifier.notifications",
        "pr_diff_notifier.reporters",
    }
    for file_path in core_dir.glob("*.py"):
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden, f"{file_path.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                for blocked in forbidden:
                    assert not (
                        node.module == blocked or node.module.startswith(blocked + ".")
                    ), f"{file_path.name} imports from {node.module}"


def test_source_tree_has_no_global_chdir_or_import_time_env_reads():
    files = [
        REPO_ROOT / "pr_diff_tracker.py",
        *(REPO_ROOT / "src" / "pr_diff_notifier").rglob("*.py"),
    ]
    for file_path in files:
        source = file_path.read_text(encoding="utf-8")
        assert "os.chdir" not in source, f"os.chdir found in {file_path}"
        tree = ast.parse(source, filename=str(file_path))
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                segment = ast.get_source_segment(source, node) or ""
                assert "os.environ" not in segment, f"import-time os.environ in {file_path}"
                assert "os.getenv" not in segment, f"import-time os.getenv in {file_path}"


def test_cli_help_and_version_do_not_require_git_or_smtp_configuration(monkeypatch):
    _clear_notifier_env(monkeypatch)

    help_result = RUNNER.invoke(app, ["--help"])
    assert help_result.exit_code == EXIT_SUCCESS
    assert "scan" in help_result.output
    assert "--version" in help_result.output

    scan_help = RUNNER.invoke(app, ["scan", "--help"])
    assert scan_help.exit_code == EXIT_SUCCESS
    assert "--extensions" in scan_help.output
    assert "--detail" in scan_help.output

    version_result = RUNNER.invoke(app, ["--version"])
    assert version_result.exit_code == EXIT_SUCCESS
    assert f"pr-diff-notifier {__version__}" in version_result.output

    short_version = RUNNER.invoke(app, ["-V"])
    assert short_version.exit_code == EXIT_SUCCESS
    assert f"pr-diff-notifier {__version__}" in short_version.output


def test_cli_scan_sends_privacy_first_summary_without_mutating_cwd(
    git_repo, tmp_path, monkeypatch
):
    commit = _prepare_toml_change(git_repo)
    other_dir = tmp_path / "outside-cwd"
    other_dir.mkdir()
    monkeypatch.chdir(other_dir)
    _set_env(monkeypatch, _base_env(git_repo, commit))

    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp) as smtp_cls:
        result = RUNNER.invoke(app, ["scan"])

    assert result.exit_code == EXIT_SUCCESS
    assert os.getcwd() == str(other_dir)
    smtp_cls.assert_called_once_with("smtp.example.com", 587, timeout=30.0)
    smtp.send_message.assert_called_once()
    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "config.toml" in body
    assert "1 added, 0 deleted" in body
    assert "b = 2" not in body
    assert "Dev Author" not in body


def test_cli_scan_supports_extensions_and_detail_options_from_outside_repo(
    git_repo, tmp_path, monkeypatch
):
    git_repo.write("notes.txt", "line1\n")
    git_repo.commit_all("add notes", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("notes.txt", 'line1\npassword = "top-secret"\n')
    commit = git_repo.commit_all("add secret line", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    outside = tmp_path / "caller-dir"
    outside.mkdir()
    monkeypatch.chdir(outside)

    env = _base_env(git_repo, commit)
    env.pop("BUILD_REPOSITORY_LOCALPATH")
    env.pop("BUILD_SOURCEVERSION")
    _set_env(monkeypatch, env)

    smtp = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp):
        result = RUNNER.invoke(
            app,
            [
                "scan",
                "--extensions",
                "txt",
                "--repo-path",
                str(git_repo.path),
                "--commit",
                commit,
                "--detail",
            ],
        )

    assert result.exit_code == EXIT_SUCCESS
    assert os.getcwd() == str(outside)
    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "notes.txt" in body
    assert "[REDACTED]" in body
    assert "top-secret" not in body
    assert "Dev Author" in body


def test_cli_scan_preserves_standardized_exit_codes(git_repo, monkeypatch):
    _clear_notifier_env(monkeypatch)
    missing_env = RUNNER.invoke(app, ["scan"])
    assert missing_env.exit_code == EXIT_CONFIGURATION
    assert "Missing required environment variables." in missing_env.output

    commit = _prepare_toml_change(git_repo)
    bad_ref_env = _base_env(git_repo, commit)
    bad_ref_env["SYSTEM_PULLREQUEST_TARGETBRANCH"] = "refs/heads/does-not-exist"
    _set_env(monkeypatch, bad_ref_env)
    bad_ref = RUNNER.invoke(app, ["scan"])
    assert bad_ref.exit_code == EXIT_ANALYSIS
    assert "Unable to scan:" in bad_ref.output

    _set_env(monkeypatch, _base_env(git_repo, commit))
    with patch(
        "pr_diff_notifier.cli.render_html_report",
        side_effect=RenderingError(),
    ):
        render_fail = RUNNER.invoke(app, ["scan"])
    assert render_fail.exit_code == EXIT_ANALYSIS
    assert "Report rendering failed." in render_fail.output

    with patch(
        "pr_diff_notifier.notifications.email.smtplib.SMTP",
        side_effect=OSError("smtp down secret=abc123"),
    ):
        smtp_fail = RUNNER.invoke(app, ["scan"])
    assert smtp_fail.exit_code == EXIT_NOTIFICATION
    assert "Failed to send email." in smtp_fail.output
    assert "abc123" not in smtp_fail.output


def test_runtime_smtp_config_reacts_to_env_changes_without_module_reload(monkeypatch):
    _set_env(
        monkeypatch,
        {
            "SMTP_SERVER": "first.smtp.example",
            "SMTP_PORT": "2525",
            "EMAIL_USER": "first@example.com",
            "TEAM_EMAIL": "team@example.com",
        },
    )
    smtp_one = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp_one) as cls_one:
        send_email("one", "<p>1</p>")
    cls_one.assert_called_once_with("first.smtp.example", 2525, timeout=30.0)

    monkeypatch.setenv("SMTP_SERVER", "second.smtp.example")
    monkeypatch.setenv("SMTP_PORT", "587")
    smtp_two = MagicMock()
    with patch("pr_diff_notifier.notifications.email.smtplib.SMTP", return_value=smtp_two) as cls_two:
        send_email("two", "<p>2</p>")
    cls_two.assert_called_once_with("second.smtp.example", 587, timeout=30.0)


def test_legacy_script_subprocess_preserves_exit_codes_outside_repo(tmp_path):
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in NOTIFIER_ENV_KEYS
    }
    completed = subprocess.run(
        [sys.executable, str(REPO_ROOT / "pr_diff_tracker.py")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == EXIT_CONFIGURATION
    assert "Missing required environment variables." in completed.stdout
