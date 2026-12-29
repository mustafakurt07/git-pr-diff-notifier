"""Legacy script entrypoint and compatibility wrapper for pr_diff_notifier.

Prefer invoking the installed CLI (`pr-diff-notifier scan`) or importing from
the `pr_diff_notifier` package directly.
"""

from __future__ import annotations

import os
import smtplib
import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from pr_diff_notifier.core.config import DEFAULT_EXTENSION  # noqa: E402
from pr_diff_notifier.core.errors import (  # noqa: E402
    EXIT_ANALYSIS,
    AnalysisError,
    NotifierError,
)
from pr_diff_notifier.core.git_client import GitClientError  # noqa: E402
from pr_diff_notifier.core.models import DeliveryResult, FileChange  # noqa: E402
from pr_diff_notifier.core.scan_context import (  # noqa: E402
    ScanContext,
    list_changed_files,
    scan_commit_messages,
)
from pr_diff_notifier.core.service import (  # noqa: E402
    analyze_changed_file as _analyze_changed_file,
    lookup_author,
    run_scan_workflow,
)
from pr_diff_notifier.notifications.email import (  # noqa: E402
    send_email as _send_email,
)
from pr_diff_notifier.providers.azure_devops import (  # noqa: E402
    load_azure_devops_scan,
)
from pr_diff_notifier.reporters.html_report import (  # noqa: E402
    render_html_report,
    render_subject,
)
from pr_diff_notifier.security.sanitized_log import log_error  # noqa: E402


def analyze_changed_file(
    context: ScanContext,
    file_path: str,
    include_authors: bool = True,
) -> FileChange | None:
    return _analyze_changed_file(
        context,
        file_path,
        include_authors=include_authors,
    )


def get_changed_lines_for_scan(
    context: ScanContext,
    file_path: str,
    include_authors: bool = True,
) -> FileChange | None:
    return analyze_changed_file(context, file_path, include_authors=include_authors)


def get_changed_lines(
    file_path: str,
    base_commit: str,
    target_commit: str,
) -> FileChange | None:
    try:
        context = ScanContext.resolve(os.getcwd(), base_commit, target_commit)
        return get_changed_lines_for_scan(context, file_path, include_authors=True)
    except GitClientError as error:
        log_error("Git error: diff failed")
        raise AnalysisError("Diff failed") from error
    except AnalysisError:
        raise
    except Exception as error:
        log_error("Unexpected error: operation failed")
        raise AnalysisError("Error occurred") from error


def get_author(file_path: str, line_number: int) -> str:
    return lookup_author(file_path, line_number, repository_path=os.getcwd())


def get_changed_files(
    extensions: list[str] | tuple[str, ...],
    base_branch: str,
    current_branch: str,
) -> list[str]:
    try:
        context = ScanContext.from_branch_scan(
            os.getcwd(),
            base_branch,
            current_branch,
        )
        return list_changed_files(context, extensions)
    except GitClientError as error:
        log_error("Error: git operation failed")
        raise AnalysisError("Git operation failed") from error
    except Exception as error:
        log_error("Error: git operation failed")
        raise AnalysisError("Git operation failed") from error


def get_commit_messages(base_branch: str, current_branch: str) -> str:
    try:
        context = ScanContext.from_branch_scan(
            os.getcwd(),
            base_branch,
            current_branch,
        )
        messages = scan_commit_messages(context)
        return messages[0] if messages else "No commit message found"
    except GitClientError as error:
        log_error("Failed to get commit messages: git operation failed")
        raise AnalysisError("Error occurred") from error
    except Exception as error:
        log_error("Failed to get commit messages: git operation failed")
        raise AnalysisError("Error occurred") from error


def send_email(subject: str, body: str) -> DeliveryResult:
    return _send_email(subject, body, smtp_factory=smtplib.SMTP)


def _run_scan(argv: list[str] | None = None) -> DeliveryResult | None:
    args = sys.argv if argv is None else argv
    raw_extensions = args[1] if len(args) >= 2 else None
    scan_config, metadata = load_azure_devops_scan(extensions=raw_extensions)
    return run_scan_workflow(
        scan_config,
        metadata,
        render_body=render_html_report,
        render_subject=render_subject,
        deliver_notification=send_email,
    )


def main() -> None:
    try:
        _run_scan()
    except NotifierError as error:
        log_error(error.public_message)
        sys.exit(error.exit_code)
    except Exception:
        log_error("Unexpected error.")
        sys.exit(EXIT_ANALYSIS)


if __name__ == "__main__":
    main()
