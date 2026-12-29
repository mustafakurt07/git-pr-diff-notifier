from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LineChange:
    kind: str
    line_number: int
    content: str
    author: str | None = None


@dataclass(frozen=True)
class FileChange:
    path: str
    lines: tuple[LineChange, ...]

    @property
    def added_count(self) -> int:
        return sum(1 for line in self.lines if line.kind == "added")

    @property
    def deleted_count(self) -> int:
        return sum(1 for line in self.lines if line.kind == "deleted")


@dataclass(frozen=True)
class PullRequestMetadata:
    title: str
    base_branch: str
    source_branch: str
    pr_url: str | None = None
    trusted_hosts: frozenset[str] = frozenset()


@dataclass(frozen=True)
class PullRequestReport:
    title: str
    base_branch: str
    pr_url: str | None
    files: tuple[FileChange, ...]
    detail_enabled: bool
    commit_message: str | None = None


@dataclass(frozen=True)
class DeliveryResult:
    delivered: bool
    message: str


@dataclass(frozen=True)
class ScanOutcome:
    changed_files: tuple[str, ...]
    report: PullRequestReport | None
    notification_required: bool
