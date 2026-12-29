from __future__ import annotations

import os
from collections.abc import Iterable, Mapping

from pr_diff_notifier.core.config import (
    CopyDetectionConfig,
    ScanConfig,
    ScanLimits,
    parse_extensions,
    validate_scan_environment,
)
from pr_diff_notifier.core.models import PullRequestMetadata
from pr_diff_notifier.security.privacy import (
    build_pr_url,
    is_detailed_report,
    trusted_report_hosts,
    validate_pr_url,
)


def _strip_refs_heads(branch_name: str) -> str:
    return branch_name.replace("refs/heads/", "")


def load_azure_devops_scan(
    env: Mapping[str, str] | None = None,
    *,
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
) -> tuple[ScanConfig, PullRequestMetadata]:
    source_env = os.environ if env is None else env
    repo_dir, resolved_commit = validate_scan_environment(
        env=source_env,
        repository_path=repository_path,
        commit_hash=commit_hash,
    )

    resolved_base = _strip_refs_heads(
        base_branch
        if base_branch is not None
        else source_env.get("SYSTEM_PULLREQUEST_TARGETBRANCH", "development")
    )
    resolved_source = _strip_refs_heads(
        source_branch
        if source_branch is not None
        else source_env.get("SYSTEM_PULLREQUEST_SOURCEBRANCH", "HEAD")
    )

    collection_uri = source_env.get("SYSTEM_COLLECTIONURI", "")
    organization = collection_uri.rstrip("/").split("/")[-1]
    project = source_env.get("SYSTEM_TEAMPROJECT", "")
    repo_name = source_env.get("BUILD_REPOSITORY_NAME", "")
    pr_id = source_env.get("SYSTEM_PULLREQUEST_PULLREQUESTID", "")
    pr_title = source_env.get("SYSTEM_PULLREQUEST_TITLE", resolved_source)
    git_host_name = source_env.get("GIT_HOSTNAME", "your-pr-system.com")

    resolved_detail = (
        detail_enabled
        if detail_enabled is not None
        else is_detailed_report(env=source_env)
    )
    copy_config = CopyDetectionConfig.from_env(
        source_env,
        mode=copy_detection,
        rename_threshold=rename_threshold,
        copy_threshold=copy_threshold,
    )
    limits = ScanLimits.from_env(
        source_env,
        max_git_output_bytes=max_git_output_bytes,
        max_changed_files=max_changed_files,
        max_diff_bytes=max_diff_bytes,
        max_diff_lines=max_diff_lines,
        max_report_bytes=max_report_bytes,
    )

    trusted_hosts = frozenset(
        trusted_report_hosts(
            git_hostname=git_host_name,
            collection_uri=collection_uri,
            env=source_env,
        )
    )
    pr_link = None
    if pr_id:
        pr_link = validate_pr_url(
            build_pr_url(git_host_name, organization, project, repo_name, pr_id),
            trusted_hosts,
        )

    scan_config = ScanConfig(
        repository_path=repo_dir,
        commit_hash=resolved_commit,
        base_branch=resolved_base,
        source_branch=resolved_source,
        extensions=parse_extensions(extensions),
        detail_enabled=resolved_detail,
        copy_detection=copy_config,
        limits=limits,
    )
    metadata = PullRequestMetadata(
        title=pr_title,
        base_branch=resolved_base,
        source_branch=resolved_source,
        pr_url=pr_link,
        trusted_hosts=trusted_hosts,
    )
    return scan_config, metadata
