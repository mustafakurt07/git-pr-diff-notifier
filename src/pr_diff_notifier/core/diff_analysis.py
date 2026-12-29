from __future__ import annotations

import re
from collections.abc import Callable

from pr_diff_notifier.core.errors import AnalysisLimitError
from pr_diff_notifier.core.models import FileChange, FileChangeStatus, LineChange

HUNK_PATTERN = re.compile(r"@@ \-(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")

AuthorLookup = Callable[[str, int], str]
LineAuthorResolver = Callable[[str, int], str]


def _split_diff_sections(diff: str) -> list[str]:
    sections: list[list[str]] = []
    current: list[str] = []
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            if current:
                sections.append(current)
            current = [line]
        else:
            current.append(line)
    if current:
        sections.append(current)
    return ["\n".join(section) for section in sections]


def _section_headers(section: str) -> list[str]:
    headers: list[str] = []
    for line in section.split("\n"):
        if line.startswith("@@"):
            break
        headers.append(line)
    return headers


def extract_diff_section(
    diff: str,
    *,
    status: FileChangeStatus | None = None,
) -> str:
    sections = _split_diff_sections(diff)
    if len(sections) <= 1:
        return diff

    if status is FileChangeStatus.COPIED:
        matched = [
            section
            for section in sections
            if any(
                header.startswith(("copy from ", "copy to "))
                for header in _section_headers(section)
            )
        ]
        if matched:
            return "\n".join(matched)

    if status is FileChangeStatus.RENAMED:
        matched = [
            section
            for section in sections
            if any(
                header.startswith(("rename from ", "rename to "))
                for header in _section_headers(section)
            )
        ]
        if matched:
            return "\n".join(matched)

    return diff


def parse_unified_diff(
    file_path: str,
    diff: str | None,
    author_lookup: AuthorLookup | None = None,
    *,
    line_author_resolver: LineAuthorResolver | None = None,
    status: FileChangeStatus = FileChangeStatus.MODIFIED,
    old_path: str | None = None,
    new_path: str | None = None,
    similarity: int | None = None,
    allow_empty: bool = False,
    max_diff_lines: int | None = None,
) -> FileChange | None:
    if diff is None or not str(diff).strip():
        if not allow_empty:
            return None
        return FileChange(
            path=file_path,
            lines=(),
            status=status,
            old_path=old_path,
            new_path=new_path,
            similarity=similarity,
        )

    focused_diff = extract_diff_section(str(diff), status=status)
    lines: list[LineChange] = []
    old_line_num = 0
    new_line_num = 0
    in_hunk = False
    is_binary = False
    has_mode_change = False

    for raw_line in focused_diff.split("\n"):
        if raw_line.startswith("diff --git "):
            in_hunk = False
            continue
        if raw_line.startswith("@@"):
            match = HUNK_PATTERN.search(raw_line)
            if match:
                old_line_num = int(match.group(1))
                new_line_num = int(match.group(2))
                in_hunk = True
            continue
        if not in_hunk:
            if (
                raw_line.startswith("Binary files ") and raw_line.endswith(" differ")
            ) or raw_line == "GIT binary patch":
                is_binary = True
            elif raw_line.startswith(("old mode ", "new mode ")):
                has_mode_change = True
            continue

        if raw_line.startswith("-"):
            if max_diff_lines is not None and len(lines) >= max_diff_lines:
                raise AnalysisLimitError(
                    "Unable to scan: diff size exceeded configured limit."
                )
            author = _resolve_author(
                line_author_resolver=line_author_resolver,
                author_lookup=author_lookup,
                file_path=file_path,
                kind="deleted",
                line_number=old_line_num,
            )
            lines.append(
                LineChange(
                    kind="deleted",
                    line_number=old_line_num,
                    content=raw_line[1:],
                    author=author,
                )
            )
            old_line_num += 1
        elif raw_line.startswith("+"):
            if max_diff_lines is not None and len(lines) >= max_diff_lines:
                raise AnalysisLimitError(
                    "Unable to scan: diff size exceeded configured limit."
                )
            author = _resolve_author(
                line_author_resolver=line_author_resolver,
                author_lookup=author_lookup,
                file_path=file_path,
                kind="added",
                line_number=new_line_num,
            )
            lines.append(
                LineChange(
                    kind="added",
                    line_number=new_line_num,
                    content=raw_line[1:],
                    author=author,
                )
            )
            new_line_num += 1
        elif raw_line.startswith(" "):
            old_line_num += 1
            new_line_num += 1

    return FileChange(
        path=file_path,
        lines=tuple(lines),
        status=status,
        old_path=old_path,
        new_path=new_path,
        similarity=similarity,
        is_binary=is_binary,
        has_mode_change=has_mode_change,
    )


def _resolve_author(
    *,
    line_author_resolver: LineAuthorResolver | None,
    author_lookup: AuthorLookup | None,
    file_path: str,
    kind: str,
    line_number: int,
) -> str | None:
    if line_author_resolver is not None:
        return line_author_resolver(kind, line_number)
    if author_lookup is not None:
        return author_lookup(file_path, line_number)
    return None
