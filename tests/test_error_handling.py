from unittest.mock import patch

import pytest

from pr_diff_notifier.core.errors import (
    AnalysisError,
    ConfigurationError,
    EXIT_ANALYSIS,
    EXIT_CONFIGURATION,
    EXIT_NOTIFICATION,
    EXIT_POLICY_VIOLATION,
    EXIT_SUCCESS,
    GitError,
    NotificationError,
    RenderingError,
)
from pr_diff_notifier.core.git_client import GitClientError, GitRefNotFoundError
from pr_diff_notifier.core.models import DeliveryResult, PullRequestReport
from pr_diff_notifier.reporters.html_report import render_html_report
from tests.test_notifier_main import _base_env, _prepare_toml_change, _run_main


def test_exit_code_constants_match_issue_contract():
    assert EXIT_SUCCESS == 0
    assert EXIT_POLICY_VIOLATION == 1
    assert EXIT_CONFIGURATION == 2
    assert EXIT_ANALYSIS == 3
    assert EXIT_NOTIFICATION == 4


def test_exception_hierarchy_distinguishes_error_categories():
    assert issubclass(ConfigurationError, Exception)
    assert issubclass(GitClientError, GitError)
    assert issubclass(GitRefNotFoundError, GitError)
    assert issubclass(AnalysisError, Exception)
    assert issubclass(RenderingError, Exception)
    assert issubclass(NotificationError, Exception)
    assert ConfigurationError().exit_code == EXIT_CONFIGURATION
    assert AnalysisError().exit_code == EXIT_ANALYSIS
    assert GitRefNotFoundError().exit_code == EXIT_ANALYSIS
    assert RenderingError().exit_code == EXIT_ANALYSIS
    assert NotificationError().exit_code == EXIT_NOTIFICATION


def test_missing_scan_environment_is_configuration_error(git_repo, reload_notifier, capsys):
    notifier = reload_notifier(BUILD_REPOSITORY_LOCALPATH=str(git_repo.path))
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    captured = capsys.readouterr()

    assert exit_code == EXIT_CONFIGURATION
    assert "Missing required environment variables." in captured.out
    smtp.send_message.assert_not_called()


def test_missing_repository_path_is_configuration_error(git_repo, reload_notifier, capsys):
    env = _base_env(git_repo, "abc123")
    env["BUILD_REPOSITORY_LOCALPATH"] = str(git_repo.path / "missing-repo")
    notifier = reload_notifier(**env)
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    captured = capsys.readouterr()

    assert exit_code == EXIT_CONFIGURATION
    assert "Repository path is not available." in captured.out
    smtp.send_message.assert_not_called()


def test_missing_smtp_environment_is_configuration_error(git_repo, reload_notifier, capsys):
    commit = _prepare_toml_change(git_repo)
    env = _base_env(git_repo, commit)
    env.pop("SMTP_SERVER")
    notifier = reload_notifier(**env)
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    captured = capsys.readouterr()

    assert exit_code == EXIT_CONFIGURATION
    assert "Missing required notification environment variables." in captured.out
    smtp.send_message.assert_not_called()


def test_invalid_smtp_port_is_configuration_error(git_repo, reload_notifier):
    commit = _prepare_toml_change(git_repo)
    env = _base_env(git_repo, commit)
    env["SMTP_PORT"] = "not-a-port"
    notifier = reload_notifier(**env)
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    assert exit_code == EXIT_CONFIGURATION
    smtp.send_message.assert_not_called()


def test_missing_git_ref_is_analysis_error_not_empty_diff(git_repo, reload_notifier, capsys):
    commit = _prepare_toml_change(git_repo)
    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_TARGETBRANCH"] = "refs/heads/missing-base"
    notifier = reload_notifier(**env)
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    captured = capsys.readouterr()

    assert exit_code == EXIT_ANALYSIS
    assert "No relevant file changes found." not in captured.out
    smtp.send_message.assert_not_called()


def test_get_changed_lines_raises_instead_of_returning_failed_diff(git_repo, notifier):
    with pytest.raises(AnalysisError):
        notifier.get_changed_lines("app.toml", "not-a-commit", "HEAD")


def test_get_changed_files_raises_instead_of_returning_empty_list(git_repo, notifier):
    with pytest.raises(AnalysisError):
        notifier.get_changed_files(["toml"], "missing-base", "feature/xyz")


def test_rendering_failure_uses_analysis_exit_code(git_repo, reload_notifier, capsys):
    commit = _prepare_toml_change(git_repo)
    notifier = reload_notifier(**_base_env(git_repo, commit))

    with patch("pr_diff_tracker.render_html_report", side_effect=RenderingError()):
        exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    captured = capsys.readouterr()
    assert exit_code == EXIT_ANALYSIS
    assert "Report rendering failed." in captured.out
    smtp.send_message.assert_not_called()


def test_render_html_report_wraps_unexpected_errors():
    report = PullRequestReport(
        title="Add config",
        base_branch="development",
        pr_url=None,
        files=None,
        detail_enabled=False,
    )

    with pytest.raises(RenderingError):
        render_html_report(report, {"git.example.com"})


def test_smtp_failure_returns_delivery_result_and_exit_code_4(git_repo, reload_notifier, capsys):
    commit = _prepare_toml_change(git_repo)
    notifier = reload_notifier(**_base_env(git_repo, commit))

    exit_code, smtp = _run_main(
        notifier,
        ["pr_diff_tracker.py"],
        smtp_side_effect=OSError("smtp down secret-token"),
    )

    captured = capsys.readouterr()
    assert exit_code == EXIT_NOTIFICATION
    assert "Failed to send email." in captured.out
    assert "smtp down" not in captured.out
    assert "secret-token" not in captured.out
    smtp.send_message.assert_not_called()


def test_send_email_success_returns_explicit_delivery_result(reload_notifier):
    notifier = reload_notifier(
        SMTP_SERVER="smtp.example.com",
        SMTP_PORT="587",
        EMAIL_USER="bot@example.com",
        TEAM_EMAIL="team@example.com",
    )
    with patch("pr_diff_tracker.smtplib.SMTP"):
        result = notifier.send_email("subject", "<p>Body</p>")

    assert isinstance(result, DeliveryResult)
    assert result.delivered is True


def test_logs_redact_secrets_and_omit_source_code(git_repo, reload_notifier, capsys):
    commit = _prepare_toml_change(git_repo)
    env = _base_env(git_repo, commit)
    env["PR_REPORT_DETAIL"] = "true"
    notifier = reload_notifier(**env)

    _run_main(
        notifier,
        ["pr_diff_tracker.py"],
        smtp_side_effect=OSError("password=super-secret"),
    )

    captured = capsys.readouterr()
    assert "super-secret" not in captured.out
    assert "b = 2" not in captured.out
    assert "Failed to send email." in captured.out
