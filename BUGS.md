# Detected bugs and mismatches

This list records current behavior found while adding regression tests. The production script was left unchanged.

## Documentation mismatches

1. README runs `python3 pr_diff_notifier.py`, but the repository file is `pr_diff_tracker.py`.
2. README documents `SMTPSERVER` and `SMTPPORT`. The script reads `SMTP_SERVER` and `SMTP_PORT`.
3. README omits environment variables the script actually uses: `EMAIL_USER`, `TEAM_EMAIL`, `CONFIG_REVIEW_TEAM`, and `GIT_HOSTNAME`.

## Git and diff behavior

4. `get_changed_files()` uses `--diff-filter=MARC`, so deleted files never appear in the notification.
5. Resolved in Issue #003: file discovery, line diffs, and commit messages now share one merge-base SHA and one head SHA.
6. `get_changed_lines()` asks `git blame` for an author on every diff line, including `diff --git` and `index` metadata, while the new-file line counter is still `0`. Git prints `fatal: -L invalid line number: 0` to stderr.
7. Deleted-line attribution calls `get_author()` with the new-file line number. After a deletion, that line is a different surviving line, so the reported author is often the original author of the remaining text rather than the person who deleted it.
8. `git blame` always inspects the current working tree. It does not pin blame to `BUILD_SOURCEVERSION` or the compared commits.
9. A rename is listed under the destination path, then diffed against the base branch as if the destination were a new file. Unchanged renamed content is reported as added lines, often attributed to the original author.
10. Extension matching uses `str.endswith(ext)` with no required dot. The filter `toml` matches both `app.toml` and a file named `mytoml`. An empty extension matches every path.
11. `get_commit_messages()` returns only the newest subject in `origin/base..origin/source`. Older commit subjects in the same range are dropped.
12. The default target branch is `development` when `SYSTEM_PULLREQUEST_TARGETBRANCH` is unset.

## Email and HTML

13. Resolved in Issue #004: HTML rendering escapes filenames, authors, titles, commit messages, and source lines.
14. `send_email()` calls `starttls()` and `send_message()` and never authenticates with `login()`. Servers that require SMTP AUTH will fail.
15. Resolved in Issue #005: SMTP failures return `DeliveryResult(delivered=False)` and `main()` exits with code 4.
16. `SMTP_SERVER`, `SMTP_PORT`, `EMAIL_USER`, `TEAM_EMAIL`, `REPO_DIR`, and `CONFIGURATION_TEAM` are read at import time. Later environment changes have no effect unless the module is reloaded.

## Command execution

17. Resolved in Issue #002: Git commands now run through `GitClient` with argument lists, literal pathspecs, validated refs, and no `shell=True`.
18. Resolved in Issue #002: `get_author()` parses `git blame --porcelain` in Python instead of piping through `grep`.

## Remaining risks after Issue #005

19. Resolved in Issue #003: two-dot and three-dot ranges are no longer mixed. Scans use `merge_base..head`.
20. SMTP authentication, deleted-file reporting, blame pinning, and rename handling are still open.
21. Resolved in Issue #004: `send_email()` prints a generic failure message and no longer includes SMTP exception text.
22. Branch names from CI are resolved as `origin/<branch>` after token checks, then as a local branch. Unusual but Git-legal branch characters other than leading dashes, `..`, and path separators are still accepted and then resolved to SHAs.
23. Resolved in Issue #005: `get_changed_files()`, `get_changed_lines()`, and `get_commit_messages()` raise `AnalysisError` instead of mapping Git failures to empty or sentinel results.
24. `--diff-filter=MARC` still omits deleted files. That remains a dedicated follow-up.
25. Secret redaction covers common password, token, key, and private-key patterns. Unusual secret formats can still appear in detailed reports.
26. Summary reporting is the default. Detailed source, author, and commit-message output requires `PR_REPORT_DETAIL`.
27. Exit code 1 is reserved for a future policy-violation result and is unused.
28. Import-time SMTP and repository configuration remains in place for legacy compatibility.
