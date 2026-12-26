import re

from report_models import FileChange, LineChange


HUNK_PATTERN = re.compile(r"@@ \-(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def parse_unified_diff(file_path, diff, author_lookup=None):
    if diff is None or not str(diff).strip():
        return None

    lines = []
    old_line_num = 0
    new_line_num = 0

    for raw_line in diff.split("\n"):
        if raw_line.startswith("@@"):
            match = HUNK_PATTERN.search(raw_line)
            if match:
                old_line_num = int(match.group(1))
                new_line_num = int(match.group(2))
            continue
        if raw_line.startswith("--- ") or raw_line.startswith("+++ "):
            continue

        if raw_line.startswith("-"):
            author = _lookup_author(author_lookup, file_path, new_line_num)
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
            author = _lookup_author(author_lookup, file_path, new_line_num)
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

    if not lines:
        return FileChange(path=file_path, lines=())
    return FileChange(path=file_path, lines=tuple(lines))


def _lookup_author(author_lookup, file_path, line_number):
    if author_lookup is None:
        return None
    return author_lookup(file_path, line_number)
