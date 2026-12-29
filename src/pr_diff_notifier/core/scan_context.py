from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pr_diff_notifier.core.git_client import GitClient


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


def list_changed_files(
    context: ScanContext,
    extensions: Iterable[str],
) -> list[str]:
    ext_list = tuple(extensions)
    files = context.client().diff_name_only(
        context.merge_base_sha,
        context.head_sha,
        diff_filter="MARC",
    )
    valid_files: list[str] = []
    for path in files:
        if any(path.endswith(ext) for ext in ext_list) or "build-logic" in path:
            valid_files.append(path)
    return valid_files


def diff_file_against_scan(context: ScanContext, file_path: str) -> str:
    return context.client().diff_text(
        context.merge_base_sha,
        context.head_sha,
        file_path,
        unified=0,
    )


def scan_commit_messages(context: ScanContext) -> list[str]:
    return context.client().log_subjects(context.merge_base_sha, context.head_sha)
