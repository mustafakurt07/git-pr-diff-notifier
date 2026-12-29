from __future__ import annotations

from typing import Annotated

import typer

from pr_diff_notifier._version import __version__
from pr_diff_notifier.core.config import DEFAULT_EXTENSION
from pr_diff_notifier.core.errors import EXIT_ANALYSIS, EXIT_SUCCESS, NotifierError
from pr_diff_notifier.core.service import run_scan_workflow
from pr_diff_notifier.notifications.email import send_email
from pr_diff_notifier.providers.azure_devops import load_azure_devops_scan
from pr_diff_notifier.reporters.html_report import render_html_report, render_subject
from pr_diff_notifier.security.sanitized_log import log_error

app = typer.Typer(
    name="pr-diff-notifier",
    help="Privacy-first pull request diff notifier for sensitive repository files.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
    pretty_exceptions_show_locals=False,
)


def _version_callback(show_version: bool) -> None:
    if show_version:
        typer.echo(f"pr-diff-notifier {__version__}")
        raise typer.Exit(code=EXIT_SUCCESS)


@app.callback()
def cli_callback(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_version_callback,
            is_eager=True,
            help="Show the package version and exit.",
        ),
    ] = False,
) -> None:
    """Pull request diff notifier CLI."""


@app.command("scan")
def scan_command(
    extensions: Annotated[
        str | None,
        typer.Option(
            "--extensions",
            "-e",
            help=f"Comma-separated file suffixes to scan (default: {DEFAULT_EXTENSION}).",
        ),
    ] = None,
    repo_path: Annotated[
        str | None,
        typer.Option(
            "--repo-path",
            help="Path to the local Git repository (defaults to BUILD_REPOSITORY_LOCALPATH).",
        ),
    ] = None,
    base_branch: Annotated[
        str | None,
        typer.Option(
            "--base-branch",
            help="Target base branch (defaults to SYSTEM_PULLREQUEST_TARGETBRANCH or development).",
        ),
    ] = None,
    source_branch: Annotated[
        str | None,
        typer.Option(
            "--source-branch",
            help="Source PR branch (defaults to SYSTEM_PULLREQUEST_SOURCEBRANCH or HEAD).",
        ),
    ] = None,
    commit: Annotated[
        str | None,
        typer.Option(
            "--commit",
            help="Head commit SHA (defaults to BUILD_SOURCEVERSION).",
        ),
    ] = None,
    detail: Annotated[
        bool | None,
        typer.Option(
            "--detail/--summary",
            help="Enable detailed source-line reporting or force privacy-first summary mode.",
        ),
    ] = None,
    copy_detection: Annotated[
        str | None,
        typer.Option(
            "--copy-detection",
            help="Copy detection mode: harder, modified, or off (defaults to PR_COPY_DETECTION or harder).",
        ),
    ] = None,
    rename_threshold: Annotated[
        int | None,
        typer.Option(
            "--rename-threshold",
            help="Rename similarity percentage 0-100 (defaults to PR_RENAME_THRESHOLD or 50).",
        ),
    ] = None,
    copy_threshold: Annotated[
        int | None,
        typer.Option(
            "--copy-threshold",
            help="Copy similarity percentage 0-100 (defaults to PR_COPY_THRESHOLD or 50).",
        ),
    ] = None,
) -> None:
    """Scan pull request changes and send a privacy-first email notification."""
    try:
        scan_config, metadata = load_azure_devops_scan(
            extensions=extensions,
            repository_path=repo_path,
            commit_hash=commit,
            base_branch=base_branch,
            source_branch=source_branch,
            detail_enabled=detail,
            copy_detection=copy_detection,
            rename_threshold=rename_threshold,
            copy_threshold=copy_threshold,
        )
        run_scan_workflow(
            scan_config,
            metadata,
            render_body=render_html_report,
            render_subject=render_subject,
            deliver_notification=send_email,
        )
    except NotifierError as error:
        log_error(error.public_message)
        raise typer.Exit(code=error.exit_code) from None
    except Exception:
        log_error("Unexpected error.")
        raise typer.Exit(code=EXIT_ANALYSIS) from None


def main() -> None:
    app()
