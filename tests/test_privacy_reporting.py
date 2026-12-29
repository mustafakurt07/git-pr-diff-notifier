from pr_diff_notifier.core.models import FileChange, LineChange, PullRequestReport
from pr_diff_notifier.reporters.html_report import render_html_report, render_subject
from pr_diff_notifier.security.privacy import (
    build_pr_url,
    escape_html,
    is_detailed_report,
    redact_secrets,
    trusted_report_hosts,
    validate_pr_url,
)
from tests.conftest import decode_html_body
from tests.test_notifier_main import _base_env, _prepare_toml_change, _run_main


TRUSTED = {"git.example.com"}


def _sample_report(detail_enabled, title="Add config", commit_message="add b", content="b = 2", author="Dev Author"):
    return PullRequestReport(
        title=title,
        base_branch="development",
        pr_url="https://git.example.com/myorg/MyProject/_git/myrepo/pullrequest/42",
        files=(
            FileChange(
                path="config.toml",
                lines=(
                    LineChange(
                        kind="added",
                        line_number=2,
                        content=content,
                        author=author,
                    ),
                ),
            ),
        ),
        detail_enabled=detail_enabled,
        commit_message=commit_message if detail_enabled else None,
    )


def test_summary_report_omits_source_authors_and_commit_messages():
    html = render_html_report(_sample_report(False), TRUSTED)

    assert "config.toml" in html
    assert "1 added, 0 deleted" in html
    assert "b = 2" not in html
    assert "Dev Author" not in html
    assert "add b" not in html
    assert "Commit Message" not in html


def test_detailed_report_includes_escaped_source_and_authors():
    html = render_html_report(_sample_report(True), TRUSTED)

    assert "b = 2" in html
    assert "Dev Author" in html
    assert "add b" in html
    assert "Line 2 Added by Dev Author" in html


def test_html_renderer_escapes_untrusted_fields():
    report = _sample_report(
        True,
        title='<script>alert("title")</script>',
        commit_message='<img src=x onerror=alert(1)>',
        content='<script>alert("src")</script>',
        author='<b>Evil</b>',
    )
    report = PullRequestReport(
        title=report.title,
        base_branch='dev"><script>',
        pr_url=report.pr_url,
        files=(
            FileChange(
                path='"><script>alert(1)</script>.toml',
                lines=report.files[0].lines,
            ),
        ),
        detail_enabled=True,
        commit_message=report.commit_message,
    )

    html = render_html_report(report, TRUSTED)

    assert "<script>" not in html
    assert "<img " not in html
    assert "<b>Evil</b>" not in html
    assert "&lt;script&gt;" in html
    assert escape_html('"><script>alert(1)</script>.toml') in html


def test_subject_escapes_title_and_branch():
    subject = render_subject("development", "<script>x</script>")

    assert "<script>" not in subject
    assert "&lt;script&gt;x&lt;/script&gt;" in subject


def test_pr_url_allows_only_trusted_http_https_hosts():
    trusted = trusted_report_hosts("git.example.com", "https://dev.azure.com/myorg/")
    safe = build_pr_url("git.example.com", "myorg", "MyProject", "myrepo", "42")

    assert validate_pr_url(safe, trusted) == safe
    assert validate_pr_url("javascript:alert(1)", trusted) is None
    assert validate_pr_url("https://evil.example/phish", trusted) is None
    assert validate_pr_url("https://user:pass@git.example.com/pr/1", trusted) is None
    assert validate_pr_url("ftp://git.example.com/pr/1", trusted) is None
    assert build_pr_url("javascript:alert(1)", "org", "proj", "repo", "1") is None


def test_untrusted_pr_url_is_omitted_from_html():
    report = PullRequestReport(
        title="Add config",
        base_branch="development",
        pr_url="https://evil.example/phish",
        files=(),
        detail_enabled=False,
    )

    html = render_html_report(report, TRUSTED)

    assert "evil.example" not in html
    assert "PR link not found" in html
    assert 'href="https://evil.example/phish"' not in html


def test_secret_redaction_runs_before_detailed_rendering():
    report = _sample_report(
        True,
        content='password = "super-secret"',
        commit_message="token=abcd1234",
    )

    html = render_html_report(report, TRUSTED)

    assert "super-secret" not in html
    assert "abcd1234" not in html
    assert "[REDACTED]" in html
    assert redact_secrets('api_key=xyz') == "[REDACTED]"


def test_detail_flag_defaults_to_summary(monkeypatch):
    monkeypatch.delenv("PR_REPORT_DETAIL", raising=False)
    assert is_detailed_report() is False
    monkeypatch.setenv("PR_REPORT_DETAIL", "true")
    assert is_detailed_report() is True


def test_main_default_email_is_summary_only(git_repo, reload_notifier):
    commit = _prepare_toml_change(git_repo)
    notifier = reload_notifier(**_base_env(git_repo, commit))

    _, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    body = decode_html_body(smtp.send_message.call_args[0][0])

    assert "config.toml" in body
    assert "b = 2" not in body
    assert "Dev Author" not in body
    assert "add b" not in body


def test_main_detailed_opt_in_redacts_secrets_and_escapes_html(git_repo, reload_notifier):
    git_repo.write("config.toml", "a = 1\n")
    git_repo.commit_all("add config", "Base Author", "base@example.com")
    git_repo.fetch_origin()
    git_repo.start_branch("feature/xyz")
    git_repo.write("config.toml", 'a = 1\npassword = "super-secret"\nname = "<script>x</script>"\n')
    commit = git_repo.commit_all("add secrets", "Dev Author", "dev@example.com")
    git_repo.fetch_origin()

    env = _base_env(git_repo, commit)
    env["PR_REPORT_DETAIL"] = "detailed"
    env["SYSTEM_PULLREQUEST_TITLE"] = "<b>Injected</b>"
    notifier = reload_notifier(**env)

    _, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    body = decode_html_body(smtp.send_message.call_args[0][0])

    assert "super-secret" not in body
    assert "[REDACTED]" in body
    assert "<script>x</script>" not in body
    assert "&lt;script&gt;x&lt;/script&gt;" in body
    assert "<b>Injected</b>" not in body
    assert "&lt;b&gt;Injected&lt;/b&gt;" in body
    assert "Dev Author" in body


def test_main_rejects_untrusted_git_hostname(git_repo, reload_notifier):
    commit = _prepare_toml_change(git_repo)
    env = _base_env(git_repo, commit)
    env["GIT_HOSTNAME"] = "javascript:alert(1)"
    notifier = reload_notifier(**env)

    _, smtp = _run_main(notifier, ["pr_diff_tracker.py"])
    body = decode_html_body(smtp.send_message.call_args[0][0])

    assert "javascript:" not in body
    assert "PR link not found" in body


def test_scan_and_smtp_logs_do_not_include_sensitive_details(git_repo, reload_notifier, capsys):
    commit = _prepare_toml_change(git_repo)
    env = _base_env(git_repo, commit)
    env["SYSTEM_PULLREQUEST_TARGETBRANCH"] = "refs/heads/missing-base"
    notifier = reload_notifier(**env)

    _run_main(notifier, ["pr_diff_tracker.py"])
    captured = capsys.readouterr()

    assert "fatal:" not in captured.out
    assert "missing-base" not in captured.out
    assert "b = 2" not in captured.out
