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
from pr_diff_notifier.security.privacy import (
    build_pr_url,
    trusted_report_hosts,
    validate_pr_url,
)

AZURE_DEVOPS_DETECT_VARS = (
    "BUILD_REPOSITORY_LOCALPATH",
    "BUILD_SOURCEVERSION",
    "SYSTEM_PULLREQUEST_TARGETBRANCH",
    "SYSTEM_PULLREQUEST_SOURCEBRANCH",
    "SYSTEM_PULLREQUEST_PULLREQUESTID",
    "SYSTEM_COLLECTIONURI",
    "SYSTEM_TEAMPROJECT",
    "BUILD_REPOSITORY_NAME",
)


def _strip_refs_heads(branch_name: str) -> str:
    return branch_name.replace("refs/heads/", "")


def validate_azure_devops_environment(
    env: Mapping[str, str] | None = None,
    *,
    repository_path: str | None = None,
    commit_hash: str | None = None,
) -> tuple[str, str]:
    source_env = os.environ if env is None else env
    repo_dir = (
        repository_path
        if repository_path is not None
        else source_env.get("BUILD_REPOSITORY_LOCALPATH")
    )
    commit = (
        commit_hash
        if commit_hash is not None
        else source_env.get("BUILD_SOURCEVERSION")
    )
    if not repo_dir or not commit:
        raise ConfigurationError("Missing required environment variables.")
    if not os.path.isdir(repo_dir):
        raise ConfigurationError("Repository path is not available.")
    return os.path.abspath(repo_dir), commit


class AzureDevOpsProvider:
    """Azure DevOps CI environment provider preserving legacy variable contracts."""

    name = "azure-devops"

    def detect(
        self,
        env: Mapping[str, str],
        *,
        base_ref: str | None = None,
        head_ref: str | None = None,
    ) -> bool:
        return any(bool(env.get(key)) for key in AZURE_DEVOPS_DETECT_VARS)

    def resolve_context(
        self,
        env: Mapping[str, str],
        *,
        repository_path: str | None = None,
        base_ref: str | None = None,
        head_ref: str | None = None,
        source_branch: str | None = None,
    ) -> ProviderContext:
        repo_dir, resolved_commit = validate_azure_devops_environment(
            env=env,
            repository_path=repository_path,
            commit_hash=head_ref,
        )

        env_target = env.get("SYSTEM_PULLREQUEST_TARGETBRANCH")
        resolved_base = (
            _strip_refs_heads(base_ref)
            if base_ref is not None
            else (_strip_refs_heads(env_target) if env_target else None)
        )
        resolved_source = _strip_refs_heads(
            source_branch
            if source_branch is not None
            else env.get("SYSTEM_PULLREQUEST_SOURCEBRANCH", "HEAD")
        )

        collection_uri = env.get("SYSTEM_COLLECTIONURI", "")
        organization = collection_uri.rstrip("/").split("/")[-1]
        project = env.get("SYSTEM_TEAMPROJECT", "")
        repo_name = env.get("BUILD_REPOSITORY_NAME", "")
        pr_id = env.get("SYSTEM_PULLREQUEST_PULLREQUESTID", "")
        pr_title = env.get("SYSTEM_PULLREQUEST_TITLE", resolved_source)
        git_host_name = env.get("GIT_HOSTNAME", "your-pr-system.com")

        trusted_hosts = frozenset(
            trusted_report_hosts(
                git_hostname=git_host_name,
                collection_uri=collection_uri,
                env=env,
            )
        )
        pr_link = None
        if pr_id:
            pr_link = validate_pr_url(
                build_pr_url(git_host_name, organization, project, repo_name, pr_id),
                trusted_hosts,
            )

        return ProviderContext(
            provider_name=self.name,
            repository_path=repo_dir,
            base_ref=resolved_base,
            head_ref=resolved_commit,
            base_branch_label=resolved_base,
            source_branch_label=resolved_source,
            title=pr_title,
            pr_url=pr_link,
            trusted_hosts=trusted_hosts,
            strict_refs=False,
            default_notify=True,
        )


def resolve_azure_devops_configuration(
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
    notify: bool | None = None,
    client: GitClient | None = None,
) -> tuple[ScanConfig, PullRequestMetadata, ResolvedYamlSources]:
    source_env = os.environ if env is None else env
    provider_ctx = AzureDevOpsProvider().resolve_context(
        source_env,
        repository_path=repository_path,
        base_ref=base_branch,
        head_ref=commit_hash,
        source_branch=source_branch,
    )
    scan_config, metadata, _, yaml_sources = resolve_provider_scan_configuration(
        provider_ctx,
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
    return scan_config, metadata, yaml_sources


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
    notify: bool | None = None,
    client: GitClient | None = None,
) -> tuple[ScanConfig, PullRequestMetadata]:
    scan_config, metadata, _ = resolve_azure_devops_configuration(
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
        notify=notify,
        client=client,
    )
    return scan_config, metadata
