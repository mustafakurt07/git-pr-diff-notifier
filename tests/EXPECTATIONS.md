# Test expectation notes

Issue #002 kept the existing regression assertions for normal Git and email behavior.

No existing test needed a changed expected value. The previous suite already expected safe public results for invalid refs:

- unknown commits still return `Diff failed`
- missing origin branches still return `[]` or `Error occurred`
- invalid blame lines still return `Unknown`

The following observable details changed for security reasons and are covered by the new tests:

- Git stderr and command lines are no longer printed. Callers still receive the same return values.
- Shell metacharacters in refs are treated as invalid Git input instead of being interpolated into a shell command.
- Filenames with spaces, quotes, globs, leading dashes, or command substitutions are processed as literal paths.
- `git diff --name-only` now uses NUL-separated output so quoted special filenames are preserved. Normal filenames keep the same public results.

## Issue #003

Existing happy-path assertions stayed the same. The following legacy results were incorrect and are now fixed:

- Diverged target-branch-only files are no longer treated as pull-request changes.
- `main()` no longer reports a missing base ref as `No relevant file changes found.` It exits with an explicit scan error.
- File discovery and line diffs use the same merge-base and head SHAs, including detached `HEAD` checkouts that provide `BUILD_SOURCEVERSION`.

## Issue #004

The following legacy behaviors were intentionally changed:

- `get_changed_lines()` now returns a structured `FileChange` instead of an HTML fragment. Error strings `Diff failed` and `Error occurred` are unchanged.
- Default `main()` emails are summary-only. They no longer include raw source lines, commit messages, or author names.
- Detailed line, author, and commit-message output requires `PR_REPORT_DETAIL`.
- HTML special characters in analysis results stay raw; rendering escapes them.
- SMTP failures log `Failed to send email.` without the underlying exception text.
- Untrusted or non-HTTP PR URLs are omitted from the report.

## Issue #005

The following public API and process results changed:

- Missing required environment variables now exit `2` instead of `1`.
- Git, analysis, and rendering failures now exit `3`.
- SMTP delivery failure now exits `4`. `send_email()` returns `DeliveryResult`.
- `get_changed_lines()` raises `AnalysisError` instead of returning `Diff failed` or `Error occurred`.
- `get_changed_files()` raises `AnalysisError` instead of returning `[]` after a Git failure.
- `get_commit_messages()` raises `AnalysisError` instead of returning `Error occurred`.
- Exit code `1` is reserved and unused.
