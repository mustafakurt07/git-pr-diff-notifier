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

## Issue #007: advanced file change detection

Diff discovery now uses NUL-delimited `git diff --name-status -z --diff-filter=AMDRCT` over the immutable `merge_base_sha..head_sha` range (`GitClient.diff_name_status` and `parse_name_status_z`), producing typed `ChangedFileEntry` records with `FileChangeStatus` (`A`, `M`, `D`, `R`, `C`, `T`), `old_path`, `new_path`, and optional `similarity` score.

### Rename and copy detection thresholds & performance trade-offs

- Default flags: `-M50%` (`DEFAULT_RENAME_THRESHOLD = 50`), `-C50%` (`DEFAULT_COPY_THRESHOLD = 50`), and `--find-copies-harder` (`DEFAULT_FIND_COPIES_HARDER = True`).
- Why `--find-copies-harder`: plain `-C` only inspects files modified in the same diff as copy sources, so copying an unmodified template/build file (e.g. `cp base.toml copy.toml`) would be misreported as `A`. Enabling `--find-copies-harder` catches copies from unmodified tree objects.
- Performance trade-off: `--find-copies-harder` inspects unmodified repository entries as copy candidates, which is fast on typical repositories and PRs (and bounded by Git's `diff.renameLimit` and `GIT_COMMAND_TIMEOUT`), but can add overhead on very large monorepos. `GitClient.diff_name_status()` and `diff_text()` expose `rename_threshold`, `copy_threshold`, and `find_copies_harder` so future configuration can tune or disable harder copy search.

### Matching, diff isolation, and zero-hunk preservation

- Extension matching normalizes extensions to dot-prefixed lowercase suffixes on the file basename with a non-empty stem (preventing `toml` from matching `mytoml` or empty strings from matching everything), while preserving `build-logic` path monitoring.
- Monitoring rules evaluate both `old_path` and `new_path` for renamed and copied files so moving or copying a sensitive file out of a monitored suffix or `build-logic` path is still reported.
- Rename/copy diffs pass both paths with `-M`/`-C` and extract only the matching `rename from`/`copy from` section so concurrent edits to the source file do not leak into a copied file's diff.
- `FileChange` now records `status`, `old_path`, `new_path`, `similarity`, `is_binary`, and `has_mode_change`. File-level changes with zero textual hunks (pure renames, pure copies, mode changes, binary files, empty added/deleted files) are preserved and reported in HTML summaries instead of being discarded.
- Commit-pinned batch blame remains scoped to Issue #008.

## Issue #008: commit-pinned batch blame and performance optimization

Author attribution in `core/attribution.py` now uses immutable `ScanContext` commit SHAs exclusively (`git blame --no-textconv --porcelain <commit_sha> -- <path>`), never the working tree or implicit `HEAD`:

- Added lines (`+`) resolve against `(context.head_sha, entry.new_path)`.
- Deleted lines (`-`) resolve historical attribution against `(context.merge_base_sha, entry.old_path)` and render in HTML as `Deleted (previously authored by <author>)` so the original author is never misrepresented as the person who deleted the line.
- `BlameCache` caches parsed porcelain line maps per scan keyed by `(abspath(repository_path), commit_sha, path)`, replacing per-line blame subprocesses with at most one blame call per `(repo, commit, path)` and zero blame calls for zero-hunk files.
- Default summary-only mode skips both `git blame` and `git log` commit-subject lookups completely.
- Missing line/author attribution gracefully returns `"Unknown"`, while Git timeouts, output limit violations, and blame command errors propagate as typed `AnalysisError` / `AnalysisLimitError` (exit 3) without being masked.
- Copy detection mode (`PR_COPY_DETECTION`: `harder` default, `modified`, `off`) and similarity thresholds (`PR_RENAME_THRESHOLD`, `PR_COPY_THRESHOLD`) are configurable via environment variables and CLI options while preserving `-M50% -C50% --find-copies-harder` defaults.
- Configurable safety limits (`GIT_MAX_OUTPUT_BYTES`, `PR_MAX_CHANGED_FILES`, `PR_MAX_DIFF_BYTES`, `PR_MAX_DIFF_LINES`, `PR_MAX_REPORT_BYTES`) enforce bounded streaming reads in `GitClient._run()` and fail explicitly with exit code 3 instead of silently truncating security-relevant results.

## Issue #009: enterprise YAML configuration engine

Versioned (`version: 1`) YAML configuration is implemented across `core/yaml_schema.py` and `core/config_loader.py` with strict Pydantic v2 models (`extra="forbid"`, strict scalar types) and a hardened YAML loader:

- `_HardenedYamlLoader` uses YAML 1.2 boolean rules (preventing unquoted `off`/`on`/`yes`/`no` from becoming booleans), blocks YAML aliases/anchors (preventing alias bombs), rejects custom/unsafe YAML tags, rejects duplicate mapping keys and non-string keys, and enforces file size (`128 KiB`), nesting depth (`12`), and node count (`2000`) caps.
- Executable/template markers (`$(`, `${`, backticks, `{{`, `<%`) and path traversal (`..`, leading `/`, `\`) are rejected by field validators.
- Credential references must use `env:<VAR_NAME>` from `APPROVED_CREDENTIAL_ENV_VARS` and resolve to opaque `SecretValue` objects whose `str()`/`repr()` always render `[REDACTED]`.
- Repository-controlled `.pr-diff-notifier.yml` is loaded exclusively from the trusted `base_sha` via `GitClient.read_blob_text()` (`ls-tree -z` + `cat-file blob`, rejecting symlinks), never from the untrusted PR `head_sha` or working tree.
- Security boundary enforcement (`merge_trusted_and_repository_config` and `resolve_scan_configuration`) prevents repository/PR configs from weakening operator privacy settings, overriding notification destinations, or raising limits above trusted ceilings.
- Deterministic precedence: `CLI flags > Trusted CI Env > Operator YAML (--config outside repo) > Repository-base YAML > Built-in privacy-first defaults`.
- CLI adds `init`, `validate`, and `scan --config`. Full policy rule evaluation (`severity`/`actions`, `EXIT_POLICY_VIOLATION`) and new notification backends remain scoped to Issue #010+.

## Issue #010: enterprise policy and risk evaluation engine

Policy evaluation is implemented in a dedicated `src/pr_diff_notifier/policies/` package (`models.py` and `engine.py`) with zero dependency on Git subprocesses, CLI, SMTP, or reporters:

- Immutable models (`PolicyRule`, `PolicyFinding`, `DestinationRoute`, `PolicyResult`, `ScanDecision`) reuse the validated YAML schema types (`RuleConfig`, `PathMatchConfig`, `RuleConditionsConfig`, `RuleSeverity`, `RuleAction`, `FileChangeStatus`) without duplicating schema definitions.
- `PolicyEngine.evaluate()` evaluates all enabled rules deterministically against `FileChange` records (including `include`/`exclude` globs, `statuses`, and `conditions` such as `binary_only`, `mode_change_only`, and `min_changed_lines`), evaluates both `old_path` and `new_path` for renames/copies while deduplicating to one finding per `(rule, file)`, aggregates `overall_severity` independently from enforcement action (`fail` vs `warn`/`notify`/`audit`), and groups/deduplicates findings by trusted destination ID.
- Security enforcement: `merge_trusted_and_repository_config()` preserves all operator-trusted rules and isolates operator exclusions so repository/PR configs cannot disable operator rules or hide monitored paths via `monitoring.exclude`. Unsupported rule statuses or condition keys raise `ConfigurationError`.
- Combined-failure exit-code precedence: `EXIT_CONFIGURATION (2) > EXIT_ANALYSIS (3) > EXIT_POLICY_VIOLATION (1) > EXIT_NOTIFICATION (4) > EXIT_SUCCESS (0)`. Failed/incomplete scans never pass policy evaluation, and SMTP outages never mask blocking policy violations.
- Reporting remains independent from policy evaluation: `core/service.py` translates findings into decoupled `ReportPolicyFinding` records on `PullRequestReport`, and `reporters/html_report.py` renders privacy-safe summaries without importing `policies`.
- `pr-diff-notifier scan --dry-run` evaluates policies and renders/validates reports without delivering notifications, while still enforcing exit code `1` on blocking violations. External Slack/Teams/Webhook transports and reviewer APIs remain planned follow-ups.

## Issue #011: platform-independent local Git provider

Provider selection and hosting-environment parsing are now isolated behind a minimal typed `Provider` protocol (`src/pr_diff_notifier/providers/base.py`) and an immutable `ProviderContext` model (`src/pr_diff_notifier/core/models.py`):

- **Provider decoupling:** All Azure DevOps environment parsing (`SYSTEM_PULLREQUEST_*`, `BUILD_REPOSITORY_LOCALPATH`, `BUILD_SOURCEVERSION`, `SYSTEM_COLLECTIONURI`, `SYSTEM_TEAMPROJECT`, `BUILD_REPOSITORY_NAME`) lives exclusively in `providers/azure_devops.py`. `core/` (`config.py`, `config_loader.py`, `service.py`, `scan_context.py`) contains zero hosting-platform environment parsing and resolves scans solely from `ProviderContext`.
- **`LocalGitProvider` (`providers/local.py`):** Runs against any local Git repository without Azure DevOps, GitHub, GitLab, or SMTP configuration (`strict_refs=True`, `default_notify=False`). Accepts explicit `--repo-path` (default `.`), `--base`, and `--head` (default `HEAD`), supporting local branches, remote-tracking branches, commit SHAs, lightweight/annotated tags, and detached `HEAD`.
- **Single immutable SHA resolution & strict refs:** `resolve_provider_scan_configuration()` validates the repository via `GitClient.ensure_repository()`, resolves `ScanContext` once (`ScanContext.resolve()` when `strict_refs=True` so explicit refs are never silently replaced with unrelated local or remote branches), loads `.pr-diff-notifier.yml` strictly from `scan_context.base_sha`, and passes `scan_context` on `ScanConfig` so `scan_pull_request()` performs zero redundant ref resolution.
- **Read-only & zero network access:** Local scans execute strictly read-only Git commands (`rev-parse`, `merge-base`, `diff`, `cat-file`, `ls-tree`, and in detailed mode `blame`/`log`) with zero `fetch`/`pull`/`ls-remote` or working-tree mutations.
- **Typed failure handling & opt-in notifications:** Missing Git installations (`GitNotFoundError`), non-Git directories (`GitRepositoryError`), missing refs (`GitRefNotFoundError`), shallow clones (`GitShallowCloneError`), and unrelated histories (`GitMergeBaseError`) map cleanly to standardized exit code `3`, while missing/invalid paths or missing `--base` fail with exit code `2`. Local scans skip SMTP validation and delivery unless `--notify` is passed (and `--dry-run` always suppresses delivery).
- **Provider selection (`providers/registry.py`):** `--provider local|azure-devops|auto` selects `LocalGitProvider` or `AzureDevOpsProvider` explicitly, or auto-detects Azure DevOps CI first, then explicit `--base`/`--head` local scans, while preserving the legacy Azure DevOps missing-env error path and `pr_diff_tracker.py` compatibility.

## Issue #011.1: enterprise security and reliability hardening

Security stabilization across worktree normalization, policy enforcement, commit-pinned diff integrity, config trust boundaries, privacy redaction, SMTP TLS, and cross-platform subprocess handling:

- **Worktree root normalization:** `GitClient.worktree_root()` (`git rev-parse --show-toplevel`) normalizes repository paths in `ScanContext` and `config_loader.py` before config classification and trusted-base blob lookup so subdirectory scans enforce identical trust boundaries and policies as repository-root scans.
- **Mandatory policy vs. optional monitoring separation:** `scan_pull_request()` uses `PolicyEngine.matches_entry_candidate()` alongside optional monitoring selection (`_select_scan_entries`), ensuring `--extensions` and repository `monitoring.exclude` can filter optional diff monitoring without ever bypassing mandatory operator policy rules.
- **Attribute-independent commit-pinned analysis & fail-closed invariant:** `GitClient._environment()` strips inherited `GIT_*` overrides and sets `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=<devnull>`, `GIT_OPTIONAL_LOCKS=0`, while commands pass `-c core.attributesFile=<devnull>`, `-c diff.external=`, `-c diff.algorithm=myers`, `-c diff.mnemonicPrefix=false`, `-c diff.noprefix=false`, `-c core.autocrlf=false`. `GitClient.blob_metadata()` deterministically classifies binary blobs by sniffing up to 8000 bytes of the commit-pinned Git blob for NUL bytes, `diff_text()` passes `--text` for non-binary blobs, and `analyze_changed_file()` fails closed (`AnalysisError`, exit `3`) if modified regular non-binary blobs produce suppressed or binary-misclassified diff output.
- **Pre-symlink & post-symlink config trust boundary:** `_is_path_inside_repo()` walks lexical parents prior to symlink dereferencing (blocking repo-controlled file symlinks and symlinked parent directories pointing outside from promoting to trusted operator config) and also checks post-symlink resolution (blocking external symlinks pointing into the repository from promoting repo content).
- **Privacy & redaction hardening:** `redact_multiline_lines()` tracks PEM private-key blocks across consecutive diff lines (`added`/`deleted` streams independently); `html_report.py` redacts secrets in titles, subjects, base branches, file paths, authors, and policy finding reasons; `include_authors` and `include_commit_messages` are honored independently in `config_loader.py`, `service.py`, and `html_report.py` without allowing untrusted repository YAML to weaken privacy defaults.
- **SMTP transport hardening:** `notifications/email.py` passes bounded `timeout` (`SMTP_TIMEOUT`, default `30s`, max `300s`), performs `ehlo()` + `starttls(context=ssl.create_default_context())` + `ehlo()` with strict certificate and hostname verification, guarantees `quit()`/`close()` cleanup in `finally`, and treats non-empty partial recipient refusal maps from `send_message()` as delivery failures (exit `4`).
- **Cross-platform bounded subprocess IO:** `GitClient._run()` replaces POSIX-only `selectors` on pipes with a daemon reader thread enforcing monotonic deadlines, bounded byte limits, and guaranteed child termination on timeout/limit/error; `validate_timeout_seconds()`, `read_timeout_seconds()`, and Pydantic `allow_inf_nan=False` reject `NaN`/`inf`/non-positive timeouts, and trusted YAML `git.command_timeout_seconds` is wired into `GitClient` (repository YAML can only tighten below trusted ceilings). Cross-platform CI verification is defined in `.github/workflows/ci.yml` (Linux, macOS, Windows).
