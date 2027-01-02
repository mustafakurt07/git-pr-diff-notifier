from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class FileChangeStatus(str, Enum):
    ADDED = "A"
    MODIFIED = "M"
    DELETED = "D"
    RENAMED = "R"
    COPIED = "C"
    TYPE_CHANGED = "T"

    @property
    def label(self) -> str:
        return _STATUS_LABELS[self]

    @classmethod
    def from_git_code(cls, raw_status: str) -> tuple[FileChangeStatus, int | None]:
        if not raw_status:
            raise ValueError("Empty Git status code.")
        code = raw_status[0]
        try:
            status = cls(code)
        except ValueError as exc:
            raise ValueError(f"Unsupported Git status code: {raw_status!r}") from exc

        remainder = raw_status[1:]
        if status in (cls.RENAMED, cls.COPIED):
            if not remainder:
                return status, None
            if not remainder.isdigit():
                raise ValueError(f"Invalid similarity score in Git status: {raw_status!r}")
            score = int(remainder)
            if not (0 <= score <= 100):
                raise ValueError(f"Similarity score out of range: {score}")
            return status, score

        if remainder:
            raise ValueError(f"Unexpected trailing characters in Git status: {raw_status!r}")
        return status, None


_STATUS_LABELS: dict[FileChangeStatus, str] = {
    FileChangeStatus.ADDED: "added",
    FileChangeStatus.MODIFIED: "modified",
    FileChangeStatus.DELETED: "deleted",
    FileChangeStatus.RENAMED: "renamed",
    FileChangeStatus.COPIED: "copied",
    FileChangeStatus.TYPE_CHANGED: "type-changed",
}


@dataclass(frozen=True)
class ChangedFileEntry:
    status: FileChangeStatus
    old_path: str | None
    new_path: str | None
    similarity: int | None = None

    @property
    def path(self) -> str:
        if self.new_path is not None:
            return self.new_path
        return self.old_path or ""

    @property
    def candidate_paths(self) -> tuple[str, ...]:
        paths: list[str] = []
        if self.old_path is not None:
            paths.append(self.old_path)
        if self.new_path is not None and self.new_path not in paths:
            paths.append(self.new_path)
        return tuple(paths)


@dataclass(frozen=True)
class LineChange:
    kind: str
    line_number: int
    content: str
    author: str | None = None


@dataclass(frozen=True)
class FileChange:
    path: str
    lines: tuple[LineChange, ...] = ()
    status: FileChangeStatus = FileChangeStatus.MODIFIED
    old_path: str | None = None
    new_path: str | None = None
    similarity: int | None = None
    is_binary: bool = False
    has_mode_change: bool = False

    def __post_init__(self) -> None:
        if self.old_path is None and self.new_path is None:
            if self.status is FileChangeStatus.ADDED:
                object.__setattr__(self, "new_path", self.path)
            elif self.status is FileChangeStatus.DELETED:
                object.__setattr__(self, "old_path", self.path)
            else:
                object.__setattr__(self, "old_path", self.path)
                object.__setattr__(self, "new_path", self.path)

    @property
    def added_count(self) -> int:
        return sum(1 for line in self.lines if line.kind == "added")

    @property
    def deleted_count(self) -> int:
        return sum(1 for line in self.lines if line.kind == "deleted")


@dataclass(frozen=True)
class ProviderContext:
    provider_name: str
    repository_path: str
    base_ref: str | None
    head_ref: str
    base_branch_label: str | None = None
    source_branch_label: str = "HEAD"
    title: str = "Local Git Diff"
    pr_url: str | None = None
    trusted_hosts: frozenset[str] = frozenset()
    strict_refs: bool = False
    default_notify: bool = True


@dataclass(frozen=True)
class PullRequestMetadata:
    title: str
    base_branch: str
    source_branch: str
    pr_url: str | None = None
    trusted_hosts: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ReportPolicyFinding:
    rule_id: str
    rule_name: str
    file_path: str
    severity: str
    action: str
    blocking: bool
    reason: str
    destinations: tuple[str, ...] = ()


@dataclass(frozen=True)
class PullRequestReport:
    title: str
    base_branch: str
    pr_url: str | None
    files: tuple[FileChange, ...]
    detail_enabled: bool
    commit_message: str | None = None
    include_authors: bool | None = None
    include_commit_messages: bool | None = None
    policy_findings: tuple[ReportPolicyFinding, ...] = ()
    overall_severity: str | None = None
    blocking_violation: bool = False
    matched_rule_ids: tuple[str, ...] = ()
    routed_destinations: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeliveryResult:
    delivered: bool
    message: str


@dataclass(frozen=True)
class ScanOutcome:
    changed_files: tuple[ChangedFileEntry, ...]
    report: PullRequestReport | None
    notification_required: bool
    policy_result: object | None = None
    decision: object | None = None
