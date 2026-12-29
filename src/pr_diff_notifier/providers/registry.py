from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path

from pr_diff_notifier.core.config import ScanConfig
from pr_diff_notifier.core.config_loader import (
    ResolvedYamlSources,
    resolve_provider_scan_configuration,
)
from pr_diff_notifier.core.errors import ConfigurationError
from pr_diff_notifier.core.git_client import GitClient
from pr_diff_notifier.core.models import ProviderContext, PullRequestMetadata
from pr_diff_notifier.core.scan_context import ScanContext
from pr_diff_notifier.providers.azure_devops import AzureDevOpsProvider
from pr_diff_notifier.providers.base import Provider, ProviderName
from pr_diff_notifier.providers.local import LocalGitProvider


def select_provider(
    provider_mode: str = ProviderName.AUTO.value,
    *,
    env: Mapping[str, str] | None = None,
    base_ref: str | None = None,
    head_ref: str | None = None,
) -> Provider:
    source_env = os.environ if env is None else env
    normalized = str(provider_mode).strip().lower()
    try:
        mode = ProviderName(normalized)
    except ValueError as exc:
        valid = ", ".join(item.value for item in ProviderName)
        raise ConfigurationError(
            f"Unsupported provider '{provider_mode}'. Supported providers: {valid}."
        ) from exc

    if mode is ProviderName.LOCAL:
        return LocalGitProvider()
    if mode is ProviderName.AZURE_DEVOPS:
        return AzureDevOpsProvider()

    azure_provider = AzureDevOpsProvider()
    if azure_provider.detect(source_env, base_ref=base_ref, head_ref=head_ref):
        return azure_provider

    local_provider = LocalGitProvider()
    if local_provider.detect(source_env, base_ref=base_ref, head_ref=head_ref):
        return local_provider

    # Preserve legacy Azure DevOps missing-environment error when invoked with no CI env and no local refs.
    return azure_provider


def resolve_provider_scan(
    provider_mode: str = ProviderName.AUTO.value,
    *,
    env: Mapping[str, str] | None = None,
    config_path: str | Path | None = None,
    extensions: str | Iterable[str] | None = None,
    repository_path: str | None = None,
    base_ref: str | None = None,
    head_ref: str | None = None,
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
    notify: bool | None = None,
    client: GitClient | None = None,
) -> tuple[ProviderContext, ScanConfig, PullRequestMetadata, ScanContext, ResolvedYamlSources]:
    source_env = os.environ if env is None else env
    provider = select_provider(
        provider_mode,
        env=source_env,
        base_ref=base_ref,
        head_ref=head_ref,
    )
    provider_context = provider.resolve_context(
        source_env,
        repository_path=repository_path,
        base_ref=base_ref,
        head_ref=head_ref,
        source_branch=source_branch,
    )
    scan_config, metadata, scan_context, yaml_sources = resolve_provider_scan_configuration(
        provider_context,
        env=source_env,
        config_path=config_path,
        extensions=extensions,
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
        notify=notify,
        client=client,
    )
    return provider_context, scan_config, metadata, scan_context, yaml_sources
