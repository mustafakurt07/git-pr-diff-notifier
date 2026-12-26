# Architectural decisions

## Issue #003: merge-base scan context

A pull request scan now resolves Git references once into an immutable `ScanContext`:

- `repository_path`
- `base_sha`
- `head_sha`
- `merge_base_sha`

File discovery, line-level diffs, and commit-message lookup all compare `merge_base_sha..head_sha`. That range is the pull-request side of the history. Target-branch commits that landed after the branch point are excluded.

`main()` builds the context from the Azure DevOps variables already used by the CLI:

- base tip: `origin/<target>` with a local branch fallback
- head tip: `BUILD_SOURCEVERSION`
- source branch: kept for compatibility and used when a helper is called without a head commit

Detached `HEAD` is valid because the head SHA comes from `BUILD_SOURCEVERSION` or from `HEAD` when the source branch name is `HEAD`.

Missing refs, unrelated histories, and shallow clones that cannot produce a merge base raise typed errors (`GitRefNotFoundError`, `GitMergeBaseError`, `GitShallowCloneError`). An empty file list after a successful scan remains a normal “no relevant changes” result.

Deleted-file reporting, blame pinning, and notification/email refactoring stay out of this issue.

## Issue #004: privacy-safe reporting

Git diff analysis now returns structured `FileChange` and `LineChange` models. HTML is produced later by `html_report.py`.

Default email output is a summary: escaped title, base branch, validated PR link, file names, and added/deleted counts. Raw source lines, commit messages, and author names stay out of the default report.

Detailed reporting is opt-in through `PR_REPORT_DETAIL`. Detailed rendering redacts common secrets, then escapes the remaining text.

PR links are accepted only when they use HTTP or HTTPS and the host is one of the configured trusted destinations (`GIT_HOSTNAME` and the `SYSTEM_COLLECTIONURI` host). Other schemes, credentials, and untrusted hosts are rendered as `PR link not found`.

SMTP delivery still uses STARTTLS without authentication. SMTP authentication remains a later issue.
