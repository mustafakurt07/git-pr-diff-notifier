import sys
from unittest.mock import MagicMock, patch

import pytest

from pr_diff_notifier.core.errors import AnalysisError

from tests.conftest import decode_html_body


def _base_env(git_repo, commit_hash):
    return {
        "SMTP_SERVER": "smtp.example.com",
        "SMTP_PORT": "587",
        "EMAIL_USER": "bot@example.com",
        "TEAM_EMAIL": "team@example.com",
        "CONFIG_REVIEW_TEAM": "config@example.com",
        "BUILD_REPOSITORY_LOCALPATH": str(git_repo.path),
        "BUILD_SOURCEVERSION": commit_hash,
        "SYSTEM_PULLREQUEST_TARGETBRANCH": "refs/heads/development",
        "SYSTEM_PULLREQUEST_SOURCEBRANCH": "refs/heads/feature/xyz",
        "SYSTEM_PULLREQUEST_PULLREQUESTID": "42",
        "SYSTEM_PULLREQUEST_TITLE": "Add config",
        "SYSTEM_COLLECTIONURI": "https://dev.azure.com/myorg/",
        "SYSTEM_TEAMPROJECT": "MyProject",
        "BUILD_REPOSITORY_NAME": "myrepo",
        "GIT_HOSTNAME": "git.example.com",
    }


def _prepare_toml_change(git_repo):
    git_repo.write("config.toml", "a = 1\n")
    git_repo.write("notes.txt", "hello\n")
    git_repo.commit_all("add config", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.write("config.toml", "a = 1\nb = 2\n")
    git_repo.write("notes.txt", "hello\nworld\n")
    commit = git_repo.commit_all("add b", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()
    return commit


def _run_main(notifier, argv, smtp_side_effect=None):
    smtp = MagicMock()
    smtp_patch = (
        patch("pr_diff_tracker.smtplib.SMTP", side_effect=smtp_side_effect)
        if smtp_side_effect is not None
        else patch("pr_diff_tracker.smtplib.SMTP", return_value=smtp)
    )
    with patch.object(sys, "argv", argv), smtp_patch:
        try:
            notifier.main()
            exit_code = 0
        except SystemExit as exc:
            exit_code = exc.code
    return exit_code, smtp


def test_main_exits_when_required_environment_is_missing(git_repo, reload_notifier, capsys):
    notifier = reload_notifier(BUILD_REPOSITORY_LOCALPATH=str(git_repo.path))

    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "Missing required environment variables." in captured.out
    smtp.send_message.assert_not_called()


def test_main_exits_zero_when_no_relevant_files_changed(git_repo, reload_notifier, capsys):
    git_repo.write("notes.txt", "hello\n")
    git_repo.commit_all("add notes", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("notes.txt", "hello\nworld\n")
    commit = git_repo.commit_all("edit notes", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    notifier = reload_notifier(**_base_env(git_repo, commit))
    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "No relevant file changes found." in captured.out
    smtp.send_message.assert_not_called()


def test_main_sends_html_email_for_matching_file_changes(git_repo, reload_notifier):
    commit = _prepare_toml_change(git_repo)
    notifier = reload_notifier(**_base_env(git_repo, commit))

    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    assert exit_code == 0
    smtp.starttls.assert_called_once()
    assert "context" in smtp.starttls.call_args.kwargs
    smtp.send_message.assert_called_once()

    message = smtp.send_message.call_args[0][0]
    body = decode_html_body(message)
    assert message["Subject"] == "[PR] development - Changes in Add config"
    assert message["From"] == "bot@example.com"
    assert message["To"] == "config@example.com"
    assert message["Cc"] == "team@example.com"
    assert "Pull Request Detected" in body
    assert "Add config" in body
    assert "development" in body
    assert "https://git.example.com/myorg/MyProject/_git/myrepo/pullrequest/42" in body
    assert "config.toml" in body
    assert "1 added, 0 deleted" in body
    assert "add b" not in body
    assert "Dev Author" not in body
    assert "b = 2" not in body
    assert "notes.txt" not in body
    assert "Your CI Bot" in body


def test_main_uses_cli_extensions_instead_of_defaults(git_repo, reload_notifier):
    commit = _prepare_toml_change(git_repo)
    notifier = reload_notifier(**_base_env(git_repo, commit))

    exit_code, smtp = _run_main(notifier, ["pr_diff_tracker.py", "txt"])

    assert exit_code == 0
    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "notes.txt" in body
    assert "config.toml" not in body


def test_main_strips_refs_heads_prefix_from_branch_names(git_repo, reload_notifier):
    commit = _prepare_toml_change(git_repo)
    notifier = reload_notifier(**_base_env(git_repo, commit))

    _, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "<b>Base Branch:</b> development" in body
    assert "refs/heads/" not in body


def test_main_uses_default_git_hostname_when_unset(git_repo, reload_notifier):
    commit = _prepare_toml_change(git_repo)
    env = _base_env(git_repo, commit)
    env.pop("GIT_HOSTNAME")
    notifier = reload_notifier(**env)

    _, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "https://your-pr-system.com/myorg/MyProject/_git/myrepo/pullrequest/42" in body


def test_main_uses_fallback_pr_link_when_id_missing(git_repo, reload_notifier):
    commit = _prepare_toml_change(git_repo)
    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_PULLREQUESTID"] = ""
    notifier = reload_notifier(**env)

    _, smtp = _run_main(notifier, ["pr_diff_tracker.py"])

    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "PR link not found" in body


def test_main_uses_latest_commit_subject(git_repo, reload_notifier, notifier):
    git_repo.write("config.toml", "a = 1\n")
    git_repo.commit_all("add config", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("config.toml", "a = 1\nb = 2\n")
    git_repo.commit_all("first feature commit", "Dev Author", "dev@example.com")
    git_repo.write("config.toml", "a = 1\nb = 2\nc = 3\n")
    commit = git_repo.commit_all("second feature commit", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    assert notifier.get_commit_messages("development", "feature/xyz") == "second feature commit"

    loaded = reload_notifier(**_base_env(git_repo, commit))
    _, smtp = _run_main(loaded, ["pr_diff_tracker.py"])
    body = decode_html_body(smtp.send_message.call_args[0][0])
    assert "second feature commit" not in body
    assert "first feature commit" not in body

    detailed_env = _base_env(git_repo, commit)
    detailed_env["PR_REPORT_DETAIL"] = "true"
    detailed = reload_notifier(**detailed_env)
    _, detailed_smtp = _run_main(detailed, ["pr_diff_tracker.py"])
    detailed_body = decode_html_body(detailed_smtp.send_message.call_args[0][0])
    assert "second feature commit" in detailed_body
    assert "first feature commit" not in detailed_body


def test_get_commit_messages_returns_error_for_unknown_branch(git_repo, notifier):
    with pytest.raises(AnalysisError):
        notifier.get_commit_messages("missing-base", "feature/xyz")


def test_default_extension_constant_matches_documented_cli_default(notifier):
    assert notifier.DEFAULT_EXTENSION == "toml,kts,gradle,pro"
