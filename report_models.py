from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class LineChange:
    kind: str
    line_number: int
    content: str
    author: Optional[str] = None


@dataclass(frozen=True)
class FileChange:
    path: str
    lines: Tuple[LineChange, ...]

    @property
    def added_count(self):
        return sum(1 for line in self.lines if line.kind == "added")

    @property
    def deleted_count(self):
        return sum(1 for line in self.lines if line.kind == "deleted")


@dataclass(frozen=True)
class PullRequestReport:
    title: str
    base_branch: str
    pr_url: Optional[str]
    files: Tuple[FileChange, ...]
    detail_enabled: bool
    commit_message: Optional[str] = None


@dataclass(frozen=True)
class DeliveryResult:
    delivered: bool
    message: str
