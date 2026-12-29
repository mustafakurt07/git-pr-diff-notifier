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

## Issue #005: typed errors, exit codes and sanitized logging

Failures now use a central hierarchy in `errors.py`:

- `ConfigurationError` → exit 2
- `GitError` / `AnalysisError` / `RenderingError` → exit 3
- `NotificationError` → exit 4
- exit 0 is success
- exit 1 is reserved for a future policy violation

`main()` validates scan environment variables before Git work and notification environment variables before SMTP delivery. A failed scan is never reported as an empty diff.

`send_email()` returns an explicit `DeliveryResult`. A required notification that cannot be delivered becomes exit 4.

Logs go through `sanitized_log.py` and omit source code, credentials, and raw exception text.

Public helpers no longer hide analysis failures:

- `get_changed_lines()` returns `FileChange` or `None`, and raises `AnalysisError` on failure
- `get_changed_files()` returns a list, and raises `AnalysisError` on failure
- `get_commit_messages()` returns the newest subject, and raises `AnalysisError` on failure

## Issue #006: Python packaging and CLI architecture

The project is now structured as a `src`-layout Python package (`src/pr_diff_notifier`) managed by `pyproject.toml` (`hatchling` backend) targeting Python 3.11+:

- `pr_diff_notifier._version`: single central `__version__` source consumed by both the package and `pyproject.toml`.
- `pr_diff_notifier.core`: pure domain models, typed errors/exit codes, runtime configuration dataclasses, hardened `GitClient`, `ScanContext`, unified diff parser, and workflow orchestration (`service.py`) independent of CLI and external integrations.
- `pr_diff_notifier.providers`: CI environment adapters (`azure_devops.py`).
- `pr_diff_notifier.reporters`: structured report renderers (`html_report.py`).
- `pr_diff_notifier.notifications`: delivery transports (`email.py`) reading validated runtime SMTP settings (integer port) at call time.
- `pr_diff_notifier.security`: HTML escaping, secret redaction, PR URL validation, and sanitized logging.
- `pr_diff_notifier.cli`: Typer CLI exposing `pr-diff-notifier --help`, `--version`, and `scan` with `pretty_exceptions_enable=False` so uncaught tracebacks cannot leak local variables or source lines.

Global working-directory mutation (`os.chdir`) and import-time environment reads were removed. All Git operations execute with explicit repository paths (`cwd`).

Root `pr_diff_tracker.py` remains as a thin compatibility wrapper delegating to `pr_diff_notifier` so legacy script invocations and Azure DevOps pipelines continue to work with identical exit codes and privacy defaults.

