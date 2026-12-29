from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

from pr_diff_notifier.core.config import ScanConfig
from pr_diff_notifier.core.config_loader import resolve_scan_configuration
from pr_diff_notifier.core.models import PullRequestMetadata


def load_azure_devops_scan(
    env: Mapping[str, str] | None = None,
    *,
    config_path: str | Path | None = None,
    extensions: str | Iterable[str] | None = None,
    repository_path: str | None = None,
    commit_hash: str | None = None,
    base_branch: str | None = None,
    source_branch: str | None = None,
    detail_enabled: bool | None = None,
    copy_detection: str | None = None,
    rename_threshold: int | None = None,
    copy_threshold: int | None = None,
    max_git_output_bytes: int | None = None,
    max_changed_files: int | None = None,
    max_diff_bytes: int | None = None,
    max_diff_lines: int | None = None,
    max_report_bytes: int | None = None,
    dry_run: bool = False,
) -> tuple[ScanConfig, PullRequestMetadata]:
    scan_config, metadata, _ = resolve_scan_configuration(
        env=env,
        config_path=config_path,
        extensions=extensions,
        repository_path=repository_path,
        commit_hash=commit_hash,
        base_branch=base_branch,
        source_branch=source_branch,
        detail_enabled=detail_enabled,
        copy_detection=copy_detection,
        rename_threshold=rename_threshold,
        copy_threshold=copy_threshold,
        max_git_output_bytes=max_git_output_bytes,
        max_changed_files=max_changed_files,
        max_diff_bytes=max_diff_bytes,
        max_diff_lines=max_diff_lines,
        max_report_bytes=max_report_bytes,
        dry_run=dry_run,
    )
    return scan_config, metadata
