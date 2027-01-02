# Detected bugs and mismatches

This list records current behavior found while adding regression tests and tracks hardening progress across issues.

## Documentation mismatches

1. Resolved in Issue #006: `README.md` now documents the `pr-diff-notifier` CLI alongside the legacy `pr_diff_tracker.py` compatibility wrapper.
2. Resolved in Issue #006: `README.md` documents `SMTP_SERVER` and `SMTP_PORT` accurately.
3. Resolved in Issue #006: `README.md` documents `EMAIL_USER`, `TEAM_EMAIL`, `CONFIG_REVIEW_TEAM`, `GIT_HOSTNAME`, `PR_REPORT_DETAIL`, and `GIT_COMMAND_TIMEOUT`.

## Git and diff behavior

4. Resolved in Issue #007: `diff_name_status()` uses `--diff-filter=AMDRCT` so deleted, added, modified, renamed, copied, and type-changed files are all reported.
5. Resolved in Issue #003: file discovery, line diffs, and commit messages now share one merge-base SHA and one head SHA.
6. Resolved in Issue #007: `parse_unified_diff()` tracks hunk state (`in_hunk`) and only parses `-`/`+` lines inside `@@` hunks, never calling blame on metadata lines.
7. Resolved in Issue #008: deleted-line historical attribution now queries `merge_base_sha` and `old_path` at `old_line_num`, and HTML rendering labels it `Deleted (previously authored by <author>)` rather than `Deleted by <author>`.
8. Resolved in Issue #008: scan attribution now uses commit-pinned batch `git blame --porcelain <sha> -- <path>` via `ScanContext` and `BlameCache` instead of inspecting the working tree or implicit `HEAD`.
9. Resolved in Issue #007: renames and copies are detected via `diff --name-status -z -M50% -C50% --find-copies-harder`, monitored against both `old_path` and `new_path`, and diffed with rename/copy context so pure renames emit zero spurious added lines.
10. Resolved in Issue #007: extension matching uses exact normalized lowercase dot-prefixed suffixes on the file basename with a non-empty stem, and ignores empty extension entries.
11. `get_commit_messages()` / `scan_pull_request()` returns only the newest subject in `merge_base..head` (and only fetches subjects when detailed reporting is enabled). Older commit subjects in the same range are dropped.
12. The default target branch is `development` when `SYSTEM_PULLREQUEST_TARGETBRANCH` is unset.

## Email and HTML

13. Resolved in Issue #004: HTML rendering escapes filenames, authors, titles, commit messages, and source lines.
14. `send_email()` calls `starttls()` and `send_message()` and never authenticates with `login()`. Servers that require SMTP AUTH will fail.
15. Resolved in Issue #005: SMTP failures return `DeliveryResult(delivered=False)` and exit with code 4.
16. Resolved in Issue #006: `SMTP_SERVER`, `SMTP_PORT`, `EMAIL_USER`, `TEAM_EMAIL`, `BUILD_REPOSITORY_LOCALPATH`, and `CONFIG_REVIEW_TEAM` are now read and validated at runtime rather than at module import time, and SMTP uses the validated integer port.

## Command execution

17. Resolved in Issue #002: Git commands now run through `GitClient` with argument lists, literal pathspecs, validated refs, and no `shell=True`.
18. Resolved in Issue #002: blame output is parsed in Python instead of piping through `grep` (upgraded to commit-pinned batch porcelain parsing in Issue #008).

## Remaining risks after Issue #011.1

19. Resolved in Issue #003: two-dot and three-dot ranges are no longer mixed. Scans use `merge_base..head`.
20. SMTP authentication (`login()`) is still open for a dedicated notification/security follow-up; TLS certificate verification (`ssl.create_default_context()`), bounded `SMTP_TIMEOUT`, connection cleanup, and partial recipient refusal handling were hardened in Issue #011.1.
21. Resolved in Issue #004: `send_email()` prints a generic failure message and no longer includes SMTP exception text.
22. Azure DevOps CI branch names are resolved as `origin/<branch>` after token checks, then as a local branch (preserving existing CI pipeline behavior); `LocalGitProvider` resolves explicit `--base` and `--head` refs strictly without silent branch substitution. Unusual but Git-legal ref characters other than leading dashes, `..`, and control characters are still accepted and resolved to SHAs.
23. Resolved in Issue #005: `get_changed_files()`, `get_changed_lines()`, and `get_commit_messages()` raise `AnalysisError` instead of mapping Git failures to empty or sentinel results.
24. Resolved in Issue #007: deleted files, pure renames/copies, mode changes, binary files, and zero-hunk changes are all detected and reported.
25. Secret redaction covers common password, token, key, Bearer, AWS key, and single/multiline PEM private-key blocks across diff lines, titles, subjects, authors, paths, and policy reasons (hardened in Issue #011.1). Unusual or custom secret formats without standard prefixes/delimiters can still appear in detailed reports.
26. Summary reporting is the default. Detailed source output, `include_authors`, and `include_commit_messages` are controlled independently via trusted CLI/env/operator YAML (Issue #011.1) and cannot be enabled by repository-controlled YAML.
27. Resolved in Issue #010 & hardened in Issue #011.1: exit code 1 (`EXIT_POLICY_VIOLATION`) is enforced for blocking (`fail`) policy violations with documented combined-failure precedence (`2 > 3 > 1 > 4 > 0`), and mandatory policy evaluation can no longer be bypassed by `--extensions`, repository exclusions, subdirectory `--repo-path`, symlinked config paths, or dirty `.gitattributes`.
28. Resolved in Issue #006: import-time SMTP/repository configuration and global `os.chdir()` were removed.
29. `render_subject()` currently HTML-escapes the plain-text email Subject header (`&` becomes `&amp;`); changing this should be coordinated with existing subject regression tests in a dedicated follow-up.
30. Legacy `pr_diff_tracker.py` compatibility helper `get_author(file_path, line_number)` still queries the working tree when called directly without a `ScanContext`, while all scan workflows (`scan_pull_request`, `analyze_changed_file`, CLI `scan`, and `pr_diff_tracker.main`) use commit-pinned batch blame exclusively.
31. Resolved in Issue #008: copy detection mode (`PR_COPY_DETECTION=harder|modified|off`) and thresholds (`PR_RENAME_THRESHOLD`, `PR_COPY_THRESHOLD`) are now configurable while keeping `-M50% -C50% --find-copies-harder` as the documented default.
32. In detailed mode on very large individual files, whole-file `git blame --porcelain` may exceed `GIT_MAX_OUTPUT_BYTES` (failing explicitly with exit code 3 rather than truncating); hunk-scoped batch blame could further reduce output size for massive files in a future optimization.
33. Policy evaluation, routing grouping, and destination deduplication (Issue #010) and the platform-independent `LocalGitProvider` (Issue #011) are implemented; GitHub/GitLab provider APIs, multi-channel notification transports (Slack, Teams, generic webhooks, per-destination SMTP dispatch), and automated reviewer/PR comment APIs remain planned follow-up integrations.
34. Cross-platform portability (Issue #011.1): POSIX-only `selectors` was removed from `GitClient` and a Linux/macOS/Windows CI matrix was added in `.github/workflows/ci.yml`, but native macOS and Windows execution cannot be verified locally on this Linux environment and requires CI runner execution. Binary classification inspects the first 8000 bytes of commit-pinned blobs (matching Git's NUL heuristic); binary payloads whose first NUL byte occurs strictly after byte 8000 are not classified as binary. Local `.git/config` inside an untrusted repository could still affect low-level Git internals outside the explicitly overridden `-c` keys.
