from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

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
        repo_path = os.path.abspath(str(repository_path) if repository_path else os.getcwd())
        git_client = client or GitClient(cwd=repo_path)
        base_sha = git_client.resolve_commit(base_ref)
        head_sha = git_client.resolve_commit(head_ref)
        merge_base_sha = git_client.merge_base(base_sha, head_sha)
        return cls(
            repository_path=repo_path,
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
        repo_path = os.path.abspath(str(repository_path) if repository_path else os.getcwd())
        git_client = client or GitClient(cwd=repo_path)
        base_sha = git_client.resolve_branch_tip(base_branch)
        if head_commit:
            head_sha = git_client.resolve_commit(head_commit)
        else:
            head_sha = git_client.resolve_branch_tip(current_branch)
        merge_base_sha = git_client.merge_base(base_sha, head_sha)
        return cls(
            repository_path=repo_path,
            base_sha=base_sha,
            head_sha=head_sha,
            merge_base_sha=merge_base_sha,
        )

    def client(self) -> GitClient:
        return GitClient(cwd=self.repository_path)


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
) -> list[ChangedFileEntry]:
    entries = context.client().diff_name_status(
        context.merge_base_sha,
        context.head_sha,
    )
    return [entry for entry in entries if matches_monitoring_rules(entry, extensions)]


def list_changed_files(
    context: ScanContext,
    extensions: Iterable[str],
) -> list[str]:
    return [entry.path for entry in discover_changed_files(context, extensions)]


def diff_file_against_scan(
    context: ScanContext,
    target: ChangedFileEntry | str,
) -> str:
    if isinstance(target, ChangedFileEntry):
        if (
            target.status in (FileChangeStatus.RENAMED, FileChangeStatus.COPIED)
            and target.old_path is not None
            and target.new_path is not None
            and target.old_path != target.new_path
        ):
            return context.client().diff_text(
                context.merge_base_sha,
                context.head_sha,
                target.new_path,
                unified=0,
                old_path=target.old_path,
            )
        return context.client().diff_text(
            context.merge_base_sha,
            context.head_sha,
            target.path,
            unified=0,
        )

    return context.client().diff_text(
        context.merge_base_sha,
        context.head_sha,
        target,
        unified=0,
    )


def scan_commit_messages(context: ScanContext) -> list[str]:
    return context.client().log_subjects(context.merge_base_sha, context.head_sha)
