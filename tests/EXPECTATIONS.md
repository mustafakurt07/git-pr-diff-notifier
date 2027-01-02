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

## Issue #006

The following packaging, CLI, and runtime configuration changes are reflected in the test suite:

- Internal modules moved from repository-root flat scripts into `src/pr_diff_notifier/` (`core`, `providers`, `reporters`, `notifications`, `security`, `cli`). Existing tests now import from `pr_diff_notifier.*` while retaining legacy `pr_diff_tracker.py` compatibility coverage.
- `send_email()` reads and validates SMTP configuration at runtime instead of import time and passes the validated integer port (e.g., `587`) to `smtplib.SMTP`.
- Process working directory is never mutated (`os.chdir` removed); scans pass explicit `repository_path` to `GitClient`.
- New CLI and packaging tests cover `--help`, `--version`, `scan`, standardized exit codes, privacy-first defaults, decoupling of `core`, and legacy script execution outside the repository.

## Issue #007

The following legacy bugs were fixed and test expectations updated accordingly:

- Deleted files (`D`) are now included in change discovery and reported instead of being omitted by `--diff-filter=MARC`.
- Extension matching now uses exact normalized dot-prefixed suffixes on the basename with a non-empty stem (`toml` no longer matches `mytoml`, and empty extensions no longer match all files).
- Renames (`R`) and copies (`C`) are detected via `git diff --name-status -z -M50% -C50% --find-copies-harder`, monitored against both `old_path` and `new_path`, and diffed with rename/copy context so pure renames report `FileChangeStatus.RENAMED` with zero spurious added lines.
- File-level changes without textual diff hunks (pure renames/copies, mode changes, binary files, empty files) are preserved and trigger notifications.
- HTML summaries now include file status, optional similarity score, `old_path → new_path` for renames/copies, and `binary file` / `mode changed` / `no text diff` indicators while preserving privacy-first defaults.

## Issue #008

The following attribution, performance, and safety-limit behaviors are now enforced and tested:

- Scan attribution uses commit-pinned batch `git blame --porcelain <sha> -- <path>` exclusively (`head_sha` + `new_path` for added lines; `merge_base_sha` + `old_path` for deleted lines) and ignores dirty working trees, detached `HEAD`, and alternate branch checkouts.
- Deleted lines are rendered in detailed HTML reports as `Line N Deleted (previously authored by <author>)` rather than `Deleted by <author>`.
- Default summary-only mode performs zero `git blame` and zero `git log` subprocess calls.
- Scan-scoped `BlameCache` caches parsed blame results by `(repository_path, commit_sha, path)` and propagates real Git/timeout/limit failures as `AnalysisError` rather than masking them as `"Unknown"`.
- Copy detection (`PR_COPY_DETECTION`, `PR_RENAME_THRESHOLD`, `PR_COPY_THRESHOLD`) and size limits (`GIT_MAX_OUTPUT_BYTES`, `PR_MAX_CHANGED_FILES`, `PR_MAX_DIFF_BYTES`, `PR_MAX_DIFF_LINES`, `PR_MAX_REPORT_BYTES`) fail explicitly with exit code `2` (invalid config) or `3` (limit exceeded) without silent truncation.

## Issue #009

The following enterprise YAML configuration behaviors are covered by unit and integration tests:

- Versioned `version: 1` Pydantic schema rejects duplicate YAML keys, YAML aliases/anchors, custom/unsafe tags, multi-document streams, unknown fields, strict type mismatches, oversized/deeply-nested files, executable expressions, and unapproved or inline credentials.
- Repository `.pr-diff-notifier.yml` is loaded strictly from the trusted base branch blob (`base_sha`), ignoring PR-head edits and rejecting symlinks.
- Operator-trusted YAML (`--config` outside the repository) cannot have its privacy settings, destinations, or security limit ceilings weakened by repository configs.
- Deterministic precedence (`CLI > Env > Operator YAML > Repo-base YAML > Built-in defaults`) and missing-config fallback preserve full Azure DevOps and `pr_diff_tracker.py` legacy compatibility.
- CLI `init` and `validate` run without Git/SMTP environment variables and never print resolved secret values.

## Issue #010

The following policy evaluation, enforcement, and reporting behaviors are verified:

- `pr_diff_notifier.policies` is pure and deterministic with zero imports of Git subprocesses, CLI, SMTP, or reporters; `reporters` does not import `policies`.
- Overlapping rules, `include`/`exclude` globs, file `statuses`, `conditions` (`binary_only`, `mode_change_only`, `min_changed_lines`), dual-path rename/copy deduplication, severity aggregation, and routing deduplication produce identical deterministic results regardless of input order.
- Blocking (`fail`) policy violations return exit code `1` (`EXIT_POLICY_VIOLATION`), even when SMTP delivery fails (`2 > 3 > 1 > 4 > 0` precedence), and severity remains decoupled from enforcement action.
- `--dry-run` evaluates policies and validates rendered reports without sending notifications (0 SMTP calls) while still returning exit code `1` on blocking violations.
- Policy bypass attempts via PR-head edits or repository overrides of operator rules/exclusions are blocked.
- Repositories without policy configuration retain full backward compatibility (no Policy Evaluation section in HTML reports).

## Issue #011

The following platform-independent local Git provider behaviors are verified:

- `Provider` protocol conformance (`LocalGitProvider`, `AzureDevOpsProvider`), immutable `ProviderContext`, and complete absence of provider-specific hosting environment variable parsing inside `pr_diff_notifier.core`.
- Explicit `--provider local|azure-devops|auto` selection and auto-detection, including the local CLI workflow `pr-diff-notifier scan --provider local --repo-path . --base main --head HEAD --dry-run` with zero hosting or SMTP environment variables.
- Resolution of local branches, remote-tracking branches (`origin/main`), full/short commit SHAs, lightweight/annotated tags, and detached `HEAD` once into immutable `ScanContext` SHAs without silent ref substitution.
- Strictly read-only local execution with zero network or mutating Git commands (`fetch`, `pull`, `push`, `ls-remote`, `checkout`, etc.) and untouched dirty working trees.
- Local scans skip SMTP validation/delivery unless `--notify` is passed (and `--dry-run` overrides `--notify`).
- Trusted-base `.pr-diff-notifier.yml` loading from resolved `base_sha`, blocking policy violations (exit `1`), precedence/privacy protection, and typed error handling for missing Git (`GitNotFoundError`), invalid repositories (`GitRepositoryError`), missing refs, shallow clones, and unrelated histories, alongside full Azure DevOps and `pr_diff_tracker.py` backward compatibility.

## Issue #011.1

The following security and reliability hardening regressions were reproduced prior to fixing and are now enforced in `tests/test_security_hardening_011_1.py` (with zero skipped security regressions on Linux):

- Subdirectory `--repo-path` scans normalize to the actual Git worktree root and load the same trusted base `.pr-diff-notifier.yml` and mandatory policies as repository-root scans.
- Mandatory operator policies cannot be bypassed by CLI `--extensions` or repository `monitoring.exclude`, while legacy `--extensions` continues to filter optional monitoring.
- Dirty working-tree `.gitattributes`, `.git/info/attributes`, and mutable `.git/config` diff drivers cannot misclassify text files as binary or suppress diff hunks; commit-pinned blobs determine binary status deterministically (first 8000 bytes NUL check), and modified text blobs with suppressed diffs fail closed (`AnalysisError`, exit `3`).
- Repository-controlled file symlinks, symlinked parent directories inside the repository, and external symlinks targeting inside the repository cannot promote config files to trusted operator configuration.
- Multiline PEM private keys across consecutive diff lines and secrets embedded in titles, subjects, base branches, authors, file paths, policy reasons, and logs are redacted before rendering/output; `include_authors` and `include_commit_messages` are honored independently (skipping `git blame` / `git log` when disabled).
- `send_email()` expectations updated in `test_email_generation.py`, `test_cli_and_packaging.py`, and `test_notifier_main.py` to require bounded `timeout` (`SMTP_TIMEOUT`, default `30.0`) and `starttls(context=ssl.create_default_context())` with `CERT_REQUIRED` and `check_hostname=True`, plus guaranteed connection cleanup and failure on partial recipient refusals.
- `GitClient` removes POSIX-only `selectors` (no POSIX-only stdlib modules anywhere in `src/pr_diff_notifier/`), rejects `NaN`/`inf`/non-positive timeouts, wires trusted YAML `git.command_timeout_seconds` (clamping repo overrides to trusted ceilings), strips inherited `GIT_*` environment variables, and terminates child processes on timeout/output-limit breaches.
- **Cross-platform note:** Automated Linux, macOS, and Windows test execution is configured in `.github/workflows/ci.yml`. Locally on this Linux VM, all tests execute natively with zero skips; native macOS and Windows runner behavior (including Windows symlink permissions if Developer Mode is unavailable) cannot run locally on Linux and must be verified on GitHub Actions runners.
