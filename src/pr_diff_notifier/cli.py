from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from pr_diff_notifier._version import __version__
from pr_diff_notifier.core.config import DEFAULT_EXTENSION
from pr_diff_notifier.core.config_loader import (
    CONFIG_TEMPLATES,
    render_config_template,
)
from pr_diff_notifier.core.errors import (
    EXIT_ANALYSIS,
    EXIT_CONFIGURATION,
    EXIT_SUCCESS,
    ConfigurationError,
    NotifierError,
)
from pr_diff_notifier.core.service import run_scan_workflow
from pr_diff_notifier.core.yaml_schema import (
    DEFAULT_CONFIG_FILENAME,
    load_yaml_config_file,
)
from pr_diff_notifier.notifications.email import send_email
from pr_diff_notifier.providers.base import ProviderName
from pr_diff_notifier.providers.registry import resolve_provider_scan
from pr_diff_notifier.reporters.html_report import render_html_report, render_subject
from pr_diff_notifier.security.sanitized_log import log_error, log_info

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


@app.command("init")
def init_command(
    output: Annotated[
        Path,
        typer.Option(
            "--output",
            "-o",
            help=f"Target path for the generated configuration file (default: {DEFAULT_CONFIG_FILENAME}).",
        ),
    ] = Path(DEFAULT_CONFIG_FILENAME),
    template: Annotated[
        str,
        typer.Option(
            "--template",
            "-t",
            help=f"Starter template ({', '.join(sorted(CONFIG_TEMPLATES))}).",
        ),
    ] = "default",
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help="Overwrite the output file if it already exists.",
        ),
    ] = False,
) -> None:
    """Generate a starter .pr-diff-notifier.yml configuration file."""
    try:
        content = render_config_template(template)
        if output.exists() and not force:
            raise ConfigurationError(
                f"Configuration file already exists at '{output}'. Use --force to overwrite."
            )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(content, encoding="utf-8")
        log_info(f"Created configuration file: {output} (template: {template.strip().lower()})")
    except NotifierError as error:
        log_error(error.public_message)
        raise typer.Exit(code=error.exit_code) from None
    except OSError:
        log_error("Unable to write configuration file.")
        raise typer.Exit(code=EXIT_CONFIGURATION) from None


@app.command("validate")
def validate_command(
    config: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help=f"Path to the YAML configuration file to validate (default: {DEFAULT_CONFIG_FILENAME}).",
        ),
    ] = Path(DEFAULT_CONFIG_FILENAME),
) -> None:
    """Validate a YAML configuration file without printing secret values."""
    try:
        parsed = load_yaml_config_file(config)
        log_info(
            f"Configuration valid: version={parsed.version}, "
            f"rules={len(parsed.rules)}, "
            f"destinations={len(parsed.notifications.destinations)}, "
            f"report_mode={parsed.privacy.report_mode.value}, "
            f"copy_detection={parsed.git.copy_detection.value}"
        )
    except NotifierError as error:
        log_error(error.public_message)
        raise typer.Exit(code=error.exit_code) from None
    except Exception:
        log_error("Configuration validation failed.")
        raise typer.Exit(code=EXIT_CONFIGURATION) from None


@app.command("scan")
def scan_command(
    provider: Annotated[
        str,
        typer.Option(
            "--provider",
            "-p",
            help="Diff provider: local, azure-devops, or auto (default: auto).",
        ),
    ] = ProviderName.AUTO.value,
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            "-c",
            help="Optional path to a YAML configuration file (operator path outside repo or repo-relative path resolved from base commit).",
        ),
    ] = None,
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
            help="Path to the local Git repository (defaults to '.' for local provider or BUILD_REPOSITORY_LOCALPATH for Azure DevOps).",
        ),
    ] = None,
    base: Annotated[
        str | None,
        typer.Option(
            "--base",
            "--base-branch",
            help="Target base Git ref (branch, remote-tracking branch, tag, or commit SHA).",
        ),
    ] = None,
    head: Annotated[
        str | None,
        typer.Option(
            "--head",
            "--commit",
            help="Head Git ref or commit SHA (defaults to HEAD for local provider or BUILD_SOURCEVERSION for Azure DevOps).",
        ),
    ] = None,
    source_branch: Annotated[
        str | None,
        typer.Option(
            "--source-branch",
            help="Source PR branch label (defaults to SYSTEM_PULLREQUEST_SOURCEBRANCH or HEAD).",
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
    notify: Annotated[
        bool | None,
        typer.Option(
            "--notify/--no-notify",
            help="Explicitly enable or disable notification delivery (defaults to disabled for local provider, enabled for Azure DevOps).",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Evaluate policies and render report without delivering notifications.",
        ),
    ] = False,
) -> None:
    """Scan Git changes, evaluate policies, and optionally deliver notifications."""
    try:
        _, scan_config, metadata, _, _ = resolve_provider_scan(
            provider,
            config_path=config,
            extensions=extensions,
            repository_path=repo_path,
            base_ref=base,
            head_ref=head,
            source_branch=source_branch,
            detail_enabled=detail,
            copy_detection=copy_detection,
            rename_threshold=rename_threshold,
            copy_threshold=copy_threshold,
            dry_run=dry_run,
            notify=notify,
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
