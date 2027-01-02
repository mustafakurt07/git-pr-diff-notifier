from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pr_diff_notifier.core.config import CopyDetectionConfig
from pr_diff_notifier.core.git_client import GitClient
from pr_diff_notifier.core.models import ChangedFileEntry, FileChangeStatus


@dataclass(frozen=True)
class ScanContext:
    repository_path: str
    base_sha: str
    head_sha: str
    merge_base_sha: str

    @classmethod
    def resolve(
        cls,
        repository_path: str | Path | None,
        base_ref: str,
        head_ref: str,
        client: GitClient | None = None,
    ) -> ScanContext:
        raw_path = os.path.abspath(str(repository_path) if repository_path else os.getcwd())
        probe_client = client or GitClient(cwd=raw_path)
        worktree_path = probe_client.worktree_root()
        if client is not None and os.path.abspath(client.cwd or "") == worktree_path:
            git_client = client
        elif client is not None:
            git_client = GitClient(
                cwd=worktree_path,
                timeout=client.timeout,
                git_bin=client.git_bin,
                max_output_bytes=client.max_output_bytes,
            )
        else:
            git_client = GitClient(cwd=worktree_path)
        base_sha = git_client.resolve_commit(base_ref)
        head_sha = git_client.resolve_commit(head_ref)
        merge_base_sha = git_client.merge_base(base_sha, head_sha)
        return cls(
            repository_path=worktree_path,
            base_sha=base_sha,
            head_sha=head_sha,
            merge_base_sha=merge_base_sha,
        )

    @classmethod
    def from_branch_scan(
        cls,
        repository_path: str | Path | None,
        base_branch: str,
        current_branch: str,
        head_commit: str | None = None,
        client: GitClient | None = None,
    ) -> ScanContext:
        raw_path = os.path.abspath(str(repository_path) if repository_path else os.getcwd())
        probe_client = client or GitClient(cwd=raw_path)
        worktree_path = probe_client.worktree_root()
        if client is not None and os.path.abspath(client.cwd or "") == worktree_path:
            git_client = client
        elif client is not None:
            git_client = GitClient(
                cwd=worktree_path,
                timeout=client.timeout,
                git_bin=client.git_bin,
                max_output_bytes=client.max_output_bytes,
            )
        else:
            git_client = GitClient(cwd=worktree_path)
        base_sha = git_client.resolve_branch_tip(base_branch)
        if head_commit:
            head_sha = git_client.resolve_commit(head_commit)
        else:
            head_sha = git_client.resolve_branch_tip(current_branch)
        merge_base_sha = git_client.merge_base(base_sha, head_sha)
        return cls(
            repository_path=worktree_path,
            base_sha=base_sha,
            head_sha=head_sha,
            merge_base_sha=merge_base_sha,
        )

    def client(
        self,
        *,
        max_output_bytes: int | None = None,
        timeout: float | None = None,
    ) -> GitClient:
        return GitClient(
            cwd=self.repository_path,
            timeout=timeout,
            max_output_bytes=max_output_bytes,
        )


def normalize_extensions(extensions: Iterable[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in extensions:
        cleaned = str(raw).strip().lstrip(".").lower()
        if not cleaned:
            continue
        suffix = f".{cleaned}"
        if suffix not in seen:
            seen.add(suffix)
            normalized.append(suffix)
    return tuple(normalized)


def matches_monitored_path(path: str, normalized_extensions: tuple[str, ...]) -> bool:
    if "build-logic" in path:
        return True
    basename = path.rsplit("/", 1)[-1].lower()
    return any(
        basename.endswith(suffix) and len(basename) > len(suffix)
        for suffix in normalized_extensions
    )


def matches_monitoring_rules(
    entry: ChangedFileEntry,
    extensions: Iterable[str],
) -> bool:
    normalized = normalize_extensions(extensions)
    return any(
        matches_monitored_path(candidate, normalized)
        for candidate in entry.candidate_paths
    )


def discover_changed_files(
    context: ScanContext,
    extensions: Iterable[str],
    *,
    client: GitClient | None = None,
    copy_detection: CopyDetectionConfig | None = None,
    path_rules: object | None = None,
) -> list[ChangedFileEntry]:
    git_client = client if client is not None else context.client()
    copy_cfg = copy_detection if copy_detection is not None else CopyDetectionConfig()
    entries = git_client.diff_name_status(
        context.merge_base_sha,
        context.head_sha,
        rename_threshold=copy_cfg.rename_threshold,
        copy_threshold=copy_cfg.copy_threshold,
        copy_detection=copy_cfg.mode,
    )
    if path_rules is not None:
        return [entry for entry in entries if path_rules.matches_entry(entry)]
    return [entry for entry in entries if matches_monitoring_rules(entry, extensions)]


def list_changed_files(
    context: ScanContext,
    extensions: Iterable[str],
    *,
    client: GitClient | None = None,
    copy_detection: CopyDetectionConfig | None = None,
) -> list[str]:
    return [
        entry.path
        for entry in discover_changed_files(
            context,
            extensions,
            client=client,
            copy_detection=copy_detection,
        )
    ]


def diff_file_against_scan(
    context: ScanContext,
    target: ChangedFileEntry | str,
    *,
    client: GitClient | None = None,
    copy_detection: CopyDetectionConfig | None = None,
    max_output_bytes: int | None = None,
) -> str:
    git_client = client if client is not None else context.client()
    copy_cfg = copy_detection if copy_detection is not None else CopyDetectionConfig()
    if isinstance(target, ChangedFileEntry):
        if (
            target.status in (FileChangeStatus.RENAMED, FileChangeStatus.COPIED)
            and target.old_path is not None
            and target.new_path is not None
            and target.old_path != target.new_path
        ):
            return git_client.diff_text(
                context.merge_base_sha,
                context.head_sha,
                target.new_path,
                unified=0,
                old_path=target.old_path,
                rename_threshold=copy_cfg.rename_threshold,
                copy_threshold=copy_cfg.copy_threshold,
                copy_detection=copy_cfg.mode,
                max_output_bytes=max_output_bytes,
            )
        return git_client.diff_text(
            context.merge_base_sha,
            context.head_sha,
            target.path,
            unified=0,
            max_output_bytes=max_output_bytes,
        )

    return git_client.diff_text(
        context.merge_base_sha,
        context.head_sha,
        target,
        unified=0,
        max_output_bytes=max_output_bytes,
    )


def scan_commit_messages(
    context: ScanContext,
    *,
    client: GitClient | None = None,
) -> list[str]:
    git_client = client if client is not None else context.client()
    return git_client.log_subjects(context.merge_base_sha, context.head_sha)
