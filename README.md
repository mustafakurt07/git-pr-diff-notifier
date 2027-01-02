# pr-diff-notifier

A privacy-first pull request diff notifier that detects changes in sensitive repository files and sends structured HTML email reports in CI/CD pipelines.

## Features

- **Privacy-first reporting by default:** Sends file status, paths (`old → new` for renames/copies), and added/deleted counts without leaking raw source lines, author names, or commit messages unless explicitly opted in.
- **Full file-status detection:** Detects added (`A`), modified (`M`), deleted (`D`), renamed (`R`), copied (`C`), and type-changed (`T`) files via NUL-delimited `git diff --name-status -z`, including zero-hunk changes (pure renames, mode changes, binary files, and empty files).
- **Accurate monitoring rules:** Matches exact normalized file extensions (case-insensitive dot-prefixed suffixes) and `build-logic` paths against both old and new paths for renames and copies, with safe handling for Unicode, spaces, tabs, and newlines in filenames.
- **Secret redaction and HTML escaping:** Detailed reports redact common credentials/tokens before escaping untrusted fields.
- **Merge-base aware Git scanning:** Compares `merge_base..head` with secure argument-list execution (`shell=False`, literal pathspecs, command timeouts) and explicit rename/copy thresholds (`-M50%`, `-C50%`, `--find-copies-harder`).
- **Standardized exit codes:** Predictable CI failure categories for configuration, Git/analysis/rendering, and notification delivery.
- **Installable CLI & legacy compatibility:** Ships as a modern `src`-layout Python package with the `pr-diff-notifier` CLI while retaining `pr_diff_tracker.py` for existing pipelines.

## Requirements

- Python 3.11 or newer
- `git` CLI available on `PATH`

## Installation

Install from a local checkout:

```bash
pip install .
```

Install in editable mode with development dependencies (`pytest`, `build`):

```bash
pip install -e ".[dev]"
```

Verify the installed CLI (does not require Git or SMTP configuration):

```bash
pr-diff-notifier --version
pr-diff-notifier --help
```

## CLI Usage

Generate a starter configuration file (does not require Git or SMTP configuration):

```bash
pr-diff-notifier init
pr-diff-notifier init --template banking --output .pr-diff-notifier.yml --force
```

Validate a YAML configuration file (never prints credential values):

```bash
pr-diff-notifier validate
pr-diff-notifier validate --config examples/mobile.pr-diff-notifier.yml
```

Run a platform-independent **local Git scan** (no Azure DevOps, GitHub, GitLab, or SMTP configuration required, strictly read-only with zero network access):

```bash
pr-diff-notifier scan --provider local --repo-path . --base main --head HEAD --dry-run
pr-diff-notifier scan --provider local --repo-path /path/to/repo --base origin/main --head feature/auth
pr-diff-notifier scan --provider local --repo-path . --base v1.0.0 --head HEAD
```

Local scans support local branches, remote-tracking branches (`origin/main`), commit SHAs, lightweight/annotated tags, and detached `HEAD`. Explicit refs are resolved strictly once to immutable SHAs and are never silently substituted with another branch. Notification delivery is disabled by default for local scans; pass `--notify` (with SMTP env vars configured) to deliver email notifications explicitly.

Run a pull request scan using Azure DevOps environment variables (auto-detected with `--provider auto`, or explicit with `--provider azure-devops`, auto-discovering `.pr-diff-notifier.yml` from the trusted base commit):

```bash
pr-diff-notifier scan
pr-diff-notifier scan --provider azure-devops --config /etc/pr-diff-notifier/policy.yml
```

Override extensions or scan parameters explicitly:

```bash
pr-diff-notifier scan --extensions "kts,gradle,pro,toml"
pr-diff-notifier scan --provider local --repo-path /path/to/repo --base main --head <sha> --detail
```

Available `scan` options:

| Option | Description |
| --- | --- |
| `-p`, `--provider TEXT` | Diff provider: `local`, `azure-devops`, or `auto` (default: `auto`). |
| `-c`, `--config PATH` | Optional YAML configuration path (trusted operator file outside repo, or repo-relative path resolved strictly from the trusted base commit). |
| `-e`, `--extensions TEXT` | Comma-separated file suffixes to scan (default: `toml,kts,gradle,pro`). |
| `--repo-path TEXT` | Local repository path (defaults to `.` for `local` provider or `BUILD_REPOSITORY_LOCALPATH` for `azure-devops`). |
| `--base`, `--base-branch TEXT` | Target base Git ref: local branch, remote-tracking branch, tag, or commit SHA (required for `local` unless set in operator YAML; defaults to `SYSTEM_PULLREQUEST_TARGETBRANCH` or `development` for `azure-devops`). |
| `--head`, `--commit TEXT` | Head Git ref or commit SHA (defaults to `HEAD` for `local` provider or `BUILD_SOURCEVERSION` for `azure-devops`). |
| `--source-branch TEXT` | Source branch label (defaults to `SYSTEM_PULLREQUEST_SOURCEBRANCH` or `HEAD`). |
| `--detail` / `--summary` | Opt into detailed line/author/commit reporting or enforce summary mode. |
| `--copy-detection TEXT` | Copy detection mode: `harder` (default), `modified`, or `off`. |
| `--rename-threshold INT` | Rename similarity threshold `0..100` (default: `50`). |
| `--copy-threshold INT` | Copy similarity threshold `0..100` (default: `50`). |
| `--notify` / `--no-notify` | Explicitly enable or disable notification delivery (defaults to disabled for `local`, enabled for `azure-devops`). |
| `--dry-run` | Evaluate policies and render report without delivering notifications (no SMTP required; overrides `--notify`). |

You can also invoke the package via module execution:

```bash
python -m pr_diff_notifier scan --help
```

## Enterprise YAML Configuration (`.pr-diff-notifier.yml`)

`pr-diff-notifier` supports a versioned (`version: 1`) YAML configuration schema validated with Pydantic and a hardened YAML 1.2 loader:

- **Strict parsing:** Rejects duplicate YAML keys, YAML anchors/aliases, custom/unsafe YAML tags, unknown fields, invalid types, unsupported schema versions, files larger than 128 KiB, and nesting deeper than 12 levels.
- **No inline secrets or executable expressions:** Credential fields (`username_ref`, `password_ref`, `endpoint_ref`, `secret_ref`) accept only approved `env:<VAR_NAME>` references and never print resolved values.
- **Glob semantics (`include` / `exclude`):** POSIX repo-relative globs (`*` single segment, `?` single character, `**` zero or more directory segments). `exclude` always overrides `include`. For renamed and copied files, both `old_path` and `new_path` are evaluated.
- **Trusted-base security model:** Repository-controlled `.pr-diff-notifier.yml` is always loaded as a regular blob from the trusted base branch commit (`base_sha`), never from the untrusted PR head commit or working tree (symlinks are rejected). Pull requests and repository configs cannot weaken operator-trusted privacy settings, override notification destinations, or raise security limits above trusted ceilings.

### Deterministic Configuration Precedence (Highest → Lowest)

1. Explicit CLI flags (`--extensions`, `--detail/--summary`, `--copy-detection`, etc.)
2. Trusted CI / operator environment variables (`BUILD_*`, `SYSTEM_PULLREQUEST_*`, `SMTP_*`, `PR_*`, `GIT_*`)
3. Explicit operator-trusted YAML file (`--config <path-outside-repo>`)
4. Repository-controlled `.pr-diff-notifier.yml` loaded from the trusted base commit (`base_sha`)
5. Built-in privacy-first defaults (`summary` mode, `toml,kts,gradle,pro` + `build-logic`, `-M50% -C50% --find-copies-harder`)

### Team Examples

Ready-to-validate examples are provided under `examples/`:

- [examples/banking.pr-diff-notifier.yml](examples/banking.pr-diff-notifier.yml)
- [examples/mobile.pr-diff-notifier.yml](examples/mobile.pr-diff-notifier.yml)
- [examples/backend.pr-diff-notifier.yml](examples/backend.pr-diff-notifier.yml)
- [examples/devops.pr-diff-notifier.yml](examples/devops.pr-diff-notifier.yml)

## Configuration

All environment variables are read at runtime (not at import time).

### Scan & Pull Request Context (Azure DevOps)

| Variable Name | Required | Description |
| --- | --- | --- |
| `BUILD_REPOSITORY_LOCALPATH` | Yes (unless `--repo-path`) | Local path of the cloned Git repository. |
| `BUILD_SOURCEVERSION` | Yes (unless `--commit`) | Head commit SHA to compare against the merge base. |
| `SYSTEM_PULLREQUEST_TARGETBRANCH` | No | Target base branch (default: `development`). `refs/heads/` prefix is stripped automatically. |
| `SYSTEM_PULLREQUEST_SOURCEBRANCH` | No | Source branch (default: `HEAD`). `refs/heads/` prefix is stripped automatically. |
| `SYSTEM_PULLREQUEST_PULLREQUESTID` | No | Pull request ID used to construct the PR link. |
| `SYSTEM_PULLREQUEST_TITLE` | No | Pull request title (defaults to source branch name). |
| `SYSTEM_COLLECTIONURI` | No | Base collection URL (e.g., `https://dev.azure.com/myorg/`). |
| `SYSTEM_TEAMPROJECT` | No | Project name used in the PR URL. |
| `BUILD_REPOSITORY_NAME` | No | Repository name used in the PR URL. |
| `GIT_HOSTNAME` | No | Trusted host for PR links (default: `your-pr-system.com`). |
| `PR_REPORT_DETAIL` | No | Set to `1`, `true`, `yes`, `on`, or `detailed` to include redacted line diffs, commit-pinned batch blame authors, and latest commit subject. Disabled by default (zero `git blame` and `git log` calls). |
| `GIT_COMMAND_TIMEOUT` | No | Timeout in seconds for Git commands (default: `30.0`). |
| `PR_COPY_DETECTION` | No | Copy detection mode: `harder` (`-C --find-copies-harder`, default), `modified` (`-C`), or `off`. |
| `PR_RENAME_THRESHOLD` | No | Rename similarity threshold `0..100` (default: `50`). |
| `PR_COPY_THRESHOLD` | No | Copy similarity threshold `0..100` (default: `50`). |
| `GIT_MAX_OUTPUT_BYTES` | No | Maximum bytes accepted from a single Git subprocess before failing with exit code `3` (default: `10485760`, 10 MiB). |
| `PR_MAX_CHANGED_FILES` | No | Maximum monitored changed files per scan before failing with exit code `3` (default: `500`). |
| `PR_MAX_DIFF_BYTES` | No | Maximum bytes accepted for a single file diff before failing with exit code `3` (default: `2097152`, 2 MiB). |
| `PR_MAX_DIFF_LINES` | No | Maximum total changed lines per scan before failing with exit code `3` (default: `5000`). |
| `PR_MAX_REPORT_BYTES` | No | Maximum rendered HTML report size in UTF-8 bytes before failing with exit code `3` (default: `524288`, 512 KiB). |

> All limits fail explicitly with exit code `3` rather than silently truncating security-relevant diff or report data.

### Notification Delivery (SMTP)

Validated only when relevant changes require an email notification:

| Variable Name | Required | Description |
| --- | --- | --- |
| `SMTP_SERVER` | Yes | SMTP server hostname (e.g., `smtp.example.com`). |
| `SMTP_PORT` | Yes | SMTP port integer between `1` and `65535` (e.g., `587`). |
| `EMAIL_USER` | Yes | Sender email address (`From`). |
| `CONFIG_REVIEW_TEAM` | Conditional | Primary recipient (`To`). Falls back to `TEAM_EMAIL` if unset. |
| `TEAM_EMAIL` | Conditional | CC recipient (`Cc`), and fallback for `To` when `CONFIG_REVIEW_TEAM` is unset. |
| `SMTP_TIMEOUT` | No | Bounded SMTP connection timeout in seconds (`0 < timeout <= 300`, default: `30.0`). |

> Note: SMTP enforces certificate-verified `STARTTLS` via `ssl.create_default_context()` (`CERT_REQUIRED`, `check_hostname=True`), bounded timeouts, guaranteed connection cleanup, and treats partial recipient refusals as delivery failures (exit code `4`). SMTP `AUTH` (`login()`) and multi-channel transports remain tracked as follow-up issues.

## Policy Evaluation & Exit Codes

When a trusted YAML configuration defines `rules`, `PolicyEngine` deterministically evaluates all enabled rules against discovered `FileChange` records:

- **Mandatory policies vs. optional monitoring:** Mandatory policy evaluation is decoupled from optional monitoring filters. Passing `--extensions` or defining repository `monitoring.exclude` can filter optional diff monitoring, but never bypasses mandatory operator policy rules.
- **Worktree root & symlink trust boundary:** Subdirectory scans normalize `--repo-path` to the Git worktree root before classifying `--config` paths (checked both before and after symlink resolution so repo-controlled symlinks or symlinked directories cannot promote to operator configuration) and before loading `.pr-diff-notifier.yml` from the trusted `base_sha`.
- **Tamper-resistant commit-pinned analysis:** Commit-pinned binary classification inspects Git blob bytes directly (first 8000 bytes for NUL), diff execution isolates Git configuration and overrides dirty working-tree `.gitattributes`, and scans fail closed (exit `3`) if modified text blobs yield untrusted or suppressed diff output.
- **Severity vs. enforcement:** Risk severity (`critical`, `high`, `medium`, `low`, `info`) is tracked independently from enforcement action (`fail`, `warn`, `notify`, `audit`). Only `fail` triggers a blocking policy violation (exit `1`).
- **Dual-path & deduplication:** Renamed and copied files are evaluated against both `old_path` and `new_path` without producing duplicate findings for the same rule.
- **Routing:** Matched findings are grouped by trusted destination ID and deduplicated within each scan.
- **Dry-run:** `pr-diff-notifier scan --dry-run` runs full Git analysis, policy evaluation, and report rendering/size validation without delivering notifications, while still returning exit `1` for blocking violations.
- **Cross-platform portability:** Subprocess output and timeout enforcement uses cross-platform bounded threads rather than POSIX-only pipe selectors; `.github/workflows/ci.yml` defines automated Linux, macOS, and Windows CI matrix verification.

### Exit-Code Precedence (Combined Failures)

| Priority | Code | Meaning |
| --- | --- | --- |
| 1 | `2` | Configuration, schema, or CLI usage error (scan cannot start). |
| 2 | `3` | Git, diff analysis, size limit, rendering, or unexpected internal error (never treated as a passing policy evaluation). |
| 3 | `1` | Blocking policy violation (`fail` action). Takes precedence over notification errors so an SMTP failure never hides a policy gate. |
| 4 | `4` | Notification delivery failure (SMTP error when no blocking policy violation occurred). |
| 5 | `0` | Success (clean scan or non-blocking findings only). |

## Implemented Capabilities vs. Planned Integrations

- **Implemented today:**
  - Platform-independent `LocalGitProvider` (`--provider local`, read-only, zero network/CI/SMTP requirements, local branches, remote-tracking branches, commit SHAs, tags, and detached `HEAD`)
  - Hardened Git scanning (`merge_base..head`, `A/M/D/R/C/T`, commit-pinned batch blame, strict output/diff/report limits)
  - Enterprise YAML configuration (`init`, `validate`, `scan --config`, trusted-base resolution, approved `env:` secret refs)
  - Pure deterministic `PolicyEngine` (`include`/`exclude` globs, `statuses`, `conditions`, severity aggregation, `fail`/`warn`/`notify`/`audit`, routing deduplication, `--dry-run`, exit code `1`)
  - Privacy-first HTML email reporting with policy findings and SMTP STARTTLS delivery (`--notify` opt-in for local scans)
  - Azure DevOps CI environment integration (`--provider azure-devops` / `auto`) and `pr_diff_tracker.py` legacy wrapper
- **Planned follow-up integrations (not yet implemented):**
  - Authenticated SMTP (`login()`) and multi-channel delivery transports (Slack, Microsoft Teams, generic webhooks)
  - Additional CI/SCM providers (GitHub Actions, GitLab CI) and automated reviewer / PR comment APIs

## Migration from Legacy Script

Older pipelines invoked the root script directly:

```bash
python3 pr_diff_tracker.py "kts,gradle,pro,toml"
```

`pr_diff_tracker.py` remains available as a compatibility wrapper delegating to `pr_diff_notifier`, preserving Azure DevOps environment variables, standardized exit codes, and privacy-first defaults.

To migrate to the installed CLI:

1. Install the package in your CI environment (`pip install .` or from a built wheel).
2. Replace `python3 pr_diff_tracker.py "kts,gradle,pro,toml"` with:

   ```bash
   pr-diff-notifier scan --extensions "kts,gradle,pro,toml"
   ```

3. Keep your existing Azure DevOps and SMTP environment variables unchanged.

## Package Structure

```text
src/pr_diff_notifier/
├── _version.py          # Single central version source
├── cli.py               # Typer CLI entry point (--help, --version, init, validate, scan)
├── core/                # Provider-agnostic config, YAML schema/loader, errors, Git client, scan context, blame, workflow
├── policies/            # Pure deterministic PolicyEngine, PolicyRule/Finding/Result, ScanDecision
├── providers/           # Provider protocol, registry, LocalGitProvider, AzureDevOpsProvider
├── reporters/           # Independent report renderers (privacy-first HTML email)
├── notifications/       # Delivery backends (SMTP email)
└── security/            # HTML escaping, secret redaction, URL validation, sanitized logging
```

## Development & Testing

Run the full test suite with duration reporting:

```bash
pytest -v --durations=10
```

Build wheel and source distributions:

```bash
python -m build
```

## Author

Created by [Mustafa Kurt](https://github.com/mustafakurt07).

## License

MIT — see [LICENSE](LICENSE).
