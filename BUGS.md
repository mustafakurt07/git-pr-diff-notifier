# Detected bugs and mismatches

This list records current behavior found while adding regression tests and tracks hardening progress across issues.

## Documentation mismatches

1. Resolved in Issue #006: `README.md` now documents the `pr-diff-notifier` CLI alongside the legacy `pr_diff_tracker.py` compatibility wrapper.
2. Resolved in Issue #006: `README.md` documents `SMTP_SERVER` and `SMTP_PORT` accurately.
3. Resolved in Issue #006: `README.md` documents `EMAIL_USER`, `TEAM_EMAIL`, `CONFIG_REVIEW_TEAM`, `GIT_HOSTNAME`, `PR_REPORT_DETAIL`, and `GIT_COMMAND_TIMEOUT`.

## Git and diff behavior

4. `list_changed_files()` uses `--diff-filter=MARC`, so deleted files never appear in the notification.
5. Resolved in Issue #003: file discovery, line diffs, and commit messages now share one merge-base SHA and one head SHA.
6. `parse_unified_diff()` / `get_changed_lines()` previously invoked blame on metadata lines; metadata lines are skipped, but deleted-line attribution still queries `new_line_num`.
7. Deleted-line attribution calls `author_lookup()` with the new-file line number. After a deletion, that line is a different surviving line, so the reported author is often the original author of the remaining text rather than the person who deleted it.
8. `git blame` always inspects the current working tree. It does not pin blame to `BUILD_SOURCEVERSION` or the compared commits.
9. A rename is listed under the destination path, then diffed against the base branch as if the destination were a new file. Unchanged renamed content is reported as added lines, often attributed to the original author.
10. Extension matching uses `str.endswith(ext)` with no required dot. The filter `toml` matches both `app.toml` and a file named `mytoml`. An empty extension matches every path.
11. `get_commit_messages()` / `scan_pull_request()` returns only the newest subject in `merge_base..head`. Older commit subjects in the same range are dropped.
12. The default target branch is `development` when `SYSTEM_PULLREQUEST_TARGETBRANCH` is unset.

## Email and HTML

13. Resolved in Issue #004: HTML rendering escapes filenames, authors, titles, commit messages, and source lines.
14. `send_email()` calls `starttls()` and `send_message()` and never authenticates with `login()`. Servers that require SMTP AUTH will fail.
15. Resolved in Issue #005: SMTP failures return `DeliveryResult(delivered=False)` and exit with code 4.
16. Resolved in Issue #006: `SMTP_SERVER`, `SMTP_PORT`, `EMAIL_USER`, `TEAM_EMAIL`, `BUILD_REPOSITORY_LOCALPATH`, and `CONFIG_REVIEW_TEAM` are now read and validated at runtime rather than at module import time, and SMTP uses the validated integer port.

## Command execution

17. Resolved in Issue #002: Git commands now run through `GitClient` with argument lists, literal pathspecs, validated refs, and no `shell=True`.
18. Resolved in Issue #002: `blame_author()` parses `git blame --porcelain` in Python instead of piping through `grep`.

## Remaining risks after Issue #006

19. Resolved in Issue #003: two-dot and three-dot ranges are no longer mixed. Scans use `merge_base..head`.
20. SMTP authentication, deleted-file reporting, blame pinning, and rename handling are still open.
21. Resolved in Issue #004: `send_email()` prints a generic failure message and no longer includes SMTP exception text.
22. Branch names from CI are resolved as `origin/<branch>` after token checks, then as a local branch. Unusual but Git-legal branch characters other than leading dashes, `..`, and path separators are still accepted and then resolved to SHAs.
23. Resolved in Issue #005: `get_changed_files()`, `get_changed_lines()`, and `get_commit_messages()` raise `AnalysisError` instead of mapping Git failures to empty or sentinel results.
24. `--diff-filter=MARC` still omits deleted files. That remains a dedicated follow-up.
25. Secret redaction covers common password, token, key, and private-key patterns. Unusual secret formats can still appear in detailed reports.
26. Summary reporting is the default. Detailed source, author, and commit-message output requires `PR_REPORT_DETAIL` or `--detail`.
27. Exit code 1 is reserved for a future policy-violation result and is unused.
28. Resolved in Issue #006: import-time SMTP/repository configuration and global `os.chdir()` were removed.
29. `render_subject()` currently HTML-escapes the plain-text email Subject header (`&` becomes `&amp;`); changing this should be coordinated with existing subject regression tests in a dedicated follow-up.
30. Legacy `pr_diff_tracker.py` compatibility helpers (`get_changed_lines`, `get_author`, `get_changed_files`, `get_commit_messages`) still rely on `os.getcwd()` when called directly without a repository path, while `ScanContext`, `core.service`, and CLI `scan` operate without mutating CWD.
