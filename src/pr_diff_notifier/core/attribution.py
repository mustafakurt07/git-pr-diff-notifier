from __future__ import annotations

import os
import re
from collections.abc import Callable

from pr_diff_notifier.core.git_client import GitClient
from pr_diff_notifier.core.models import ChangedFileEntry
from pr_diff_notifier.core.scan_context import ScanContext

_PORCELAIN_HEADER_PATTERN = re.compile(
    r"\A([0-9a-f]{40}(?:[0-9a-f]{24})?)\s+(\d+)\s+(\d+)(?:\s+(\d+))?\Z"
)

LineAuthorResolver = Callable[[str, int], str]


def parse_blame_porcelain(output: str) -> dict[int, str]:
    if not output:
        return {}

    commit_authors: dict[str, str] = {}
    line_authors: dict[int, str] = {}

    current_sha: str | None = None
    current_final_line: int | None = None

    for raw_line in output.split("\n"):
        if current_sha is None:
            if not raw_line:
                continue
            match = _PORCELAIN_HEADER_PATTERN.fullmatch(raw_line)
            if match:
                current_sha = match.group(1)
                current_final_line = int(match.group(3))
            continue

        if raw_line.startswith("\t"):
            if current_final_line is not None:
                author = commit_authors.get(current_sha)
                line_authors[current_final_line] = author if author else "Unknown"
            current_sha = None
            current_final_line = None
            continue

        if raw_line.startswith("author "):
            author_name = raw_line[len("author "):].strip()
            commit_authors[current_sha] = author_name if author_name else "Unknown"

    return line_authors


class BlameCache:
    """Scan-scoped cache keyed by (repository_path, commit_sha, path)."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str, str], dict[int, str]] = {}
        self.cache_hits: int = 0
        self.cache_misses: int = 0

    def get_file_authors(
        self,
        context: ScanContext,
        commit_sha: str,
        path: str,
        *,
        client: GitClient | None = None,
    ) -> dict[int, str]:
        cache_key = (os.path.abspath(context.repository_path), commit_sha, path)
        cached = self._entries.get(cache_key)
        if cached is not None:
            self.cache_hits += 1
            return cached

        self.cache_misses += 1
        git_client = client if client is not None else context.client()
        raw_porcelain = git_client.blame_file_porcelain(commit_sha, path)
        parsed = parse_blame_porcelain(raw_porcelain)
        self._entries[cache_key] = parsed
        return parsed

    def get_line_author(
        self,
        context: ScanContext,
        commit_sha: str,
        path: str | None,
        line_number: int,
        *,
        client: GitClient | None = None,
    ) -> str:
        if not path or line_number < 1:
            return "Unknown"
        authors = self.get_file_authors(context, commit_sha, path, client=client)
        return authors.get(line_number, "Unknown")


def build_entry_author_resolver(
    context: ScanContext,
    entry: ChangedFileEntry,
    cache: BlameCache,
    *,
    client: GitClient | None = None,
) -> LineAuthorResolver:
    """Build a commit-pinned lazy author resolver for a discovered file entry.

    - Added lines are attributed against ``context.head_sha`` and ``entry.new_path``.
    - Deleted lines receive historical attribution against ``context.merge_base_sha``
      and ``entry.old_path`` (the original author of the removed line, not the deleter).
    """

    def resolve(kind: str, line_number: int) -> str:
        if kind == "added":
            return cache.get_line_author(
                context,
                context.head_sha,
                entry.new_path,
                line_number,
                client=client,
            )
        if kind == "deleted":
            return cache.get_line_author(
                context,
                context.merge_base_sha,
                entry.old_path,
                line_number,
                client=client,
            )
        return "Unknown"

    return resolve
