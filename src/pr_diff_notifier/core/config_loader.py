from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from pr_diff_notifier.core.config import (
    CopyDetectionConfig,
    DEFAULT_EXTENSION,
    DEFAULT_MAX_CHANGED_FILES,
    DEFAULT_MAX_DIFF_BYTES,
    DEFAULT_MAX_DIFF_LINES,
    DEFAULT_MAX_GIT_OUTPUT_BYTES,
    DEFAULT_MAX_REPORT_BYTES,
    ScanConfig,
    ScanLimits,
    parse_extensions,
    validate_repository_path,
)
from pr_diff_notifier.core.errors import AnalysisError, ConfigurationError
from pr_diff_notifier.core.git_client import (
    DEFAULT_TIMEOUT_SECONDS,
    GitClient,
    GitClientError,
    GitMergeBaseError,
    GitNotFoundError,
    GitOutputLimitError,
    GitRefNotFoundError,
    GitRepositoryError,
    GitShallowCloneError,
    GitTimeoutError,
    read_timeout_seconds,
)
from pr_diff_notifier.core.models import (
    ChangedFileEntry,
    ProviderContext,
    PullRequestMetadata,
)
from pr_diff_notifier.core.scan_context import ScanContext
from pr_diff_notifier.core.yaml_schema import (
    DEFAULT_CONFIG_FILENAME,
    MAX_CONFIG_FILE_BYTES,
    NotifierYamlConfig,
    PathMatchConfig,
    ReportMode,
    load_yaml_config_file,
    match_glob_pattern,
    parse_yaml_config,
)
from pr_diff_notifier.security.privacy import is_detailed_report, validate_pr_url


def _format_git_scan_error(error: GitClientError) -> str:
    if isinstance(error, GitNotFoundError):
        return "Unable to scan: git executable is not available."
    if isinstance(error, GitRepositoryError):
        return "Unable to scan: path is not a valid Git repository."
    if isinstance(error, GitShallowCloneError):
        return "Unable to scan: shallow clone does not contain merge base."
    if isinstance(error, GitRefNotFoundError):
        return "Unable to scan: required Git reference was not found."
    if isinstance(error, GitMergeBaseError):
        return "Unable to scan: merge base could not be resolved."
    if isinstance(error, GitOutputLimitError):
        return "Unable to scan: git output exceeded configured size limit."
    if isinstance(error, GitTimeoutError):
        return "Unable to scan: git command timed out."
    return "Unable to scan: git operation failed."


@dataclass(frozen=True)
class PathMatchRules:
    """Compiled path matching rules supporting include/exclude globs, extensions, and build-logic."""

    selectors: tuple[PathMatchConfig, ...] = ()
    global_exclude: tuple[str, ...] = ()
    operator_selectors: tuple[PathMatchConfig, ...] = ()
    operator_global_exclude: tuple[str, ...] = ()
    preserve_build_logic: bool = True

    @staticmethod
    def _matches_selector_group(
        path: str,
        selectors: tuple[PathMatchConfig, ...],
        excludes: tuple[str, ...],
    ) -> bool:
        if any(match_glob_pattern(path, pat) for pat in excludes):
            return False
        basename = path.rsplit("/", 1)[-1].lower()
        for selector in selectors:
            if any(match_glob_pattern(path, pat) for pat in selector.exclude):
                continue
            if any(match_glob_pattern(path, pat) for pat in selector.include):
                return True
            if selector.extensions and any(
                basename.endswith(f".{ext}") and len(basename) > len(ext) + 1
                for ext in selector.extensions
            ):
                return True
        return False

    def matches_path(self, path: str) -> bool:
        # Operator-trusted selectors are evaluated against operator exclusions only,
        # so repository excludes cannot hide files governed by mandatory operator rules.
        if self.operator_selectors and self._matches_selector_group(
            path, self.operator_selectors, self.operator_global_exclude
        ):
            return True

        if self._matches_selector_group(path, self.selectors, self.global_exclude):
            return True

        if (
            self.preserve_build_logic
            and "build-logic" in path
            and not any(match_glob_pattern(path, pat) for pat in self.global_exclude)
        ):
            return True
        return False

    def matches_entry(self, entry: ChangedFileEntry) -> bool:
        return any(self.matches_path(candidate) for candidate in entry.candidate_paths)


@dataclass(frozen=True)
class ResolvedYamlSources:
    operator_config: NotifierYamlConfig | None
    repository_config: NotifierYamlConfig | None
    effective_config: NotifierYamlConfig | None
    source_summary: str


def build_path_match_rules(
    config: NotifierYamlConfig,
    *,
    operator_config: NotifierYamlConfig | None = None,
) -> PathMatchRules | None:
    operator_rule_ids = (
        frozenset(rule.id for rule in operator_config.rules)
        if operator_config is not None
        else frozenset()
    )
    operator_global_exclude = (
        operator_config.monitoring.exclude
        if operator_config is not None and operator_config.monitoring is not None
        else ()
    )

    operator_selectors: list[PathMatchConfig] = []
    selectors: list[PathMatchConfig] = []
    global_exclude: tuple[str, ...] = ()

    if operator_config is not None and operator_config.monitoring is not None:
        if operator_config.monitoring.include or operator_config.monitoring.extensions:
            operator_selectors.append(operator_config.monitoring)

    if config.monitoring is not None:
        global_exclude = config.monitoring.exclude
        if config.monitoring.include or config.monitoring.extensions:
            selectors.append(config.monitoring)

    for rule in config.rules:
        if not rule.enabled:
            continue
        if rule.id in operator_rule_ids:
            operator_selectors.append(rule.paths)
        else:
            selectors.append(rule.paths)

    if not selectors and not operator_selectors and not global_exclude:
        return None

    return PathMatchRules(
        selectors=tuple(selectors),
        global_exclude=global_exclude,
        operator_selectors=tuple(operator_selectors),
        operator_global_exclude=operator_global_exclude,
        preserve_build_logic=True,
    )


def _is_path_inside_repo(config_path: Path, repo_dir: Path) -> Path | None:
    """Classify whether config_path originates inside or resolves into repo_dir.

    Checks lexical path components BEFORE symlink resolution so a symlink file or
    symlinked parent directory inside the repository pointing outside can NEVER be
    promoted to trusted operator configuration. Also checks post-symlink resolution
    so an external symlink pointing into the repository cannot promote repository
    content to operator configuration.
    """
    abs_cfg = Path(os.path.abspath(str(config_path)))
    abs_repo = Path(os.path.abspath(str(repo_dir)))
    real_repo = Path(os.path.realpath(str(repo_dir)))

    # 1. Direct lexical containment check (no symlink dereferencing).
    for repo_variant in (abs_repo, real_repo):
        try:
            rel = abs_cfg.relative_to(repo_variant)
            if rel != Path("."):
                return rel
        except ValueError:
            pass

    # 2. Walk lexical parents of abs_cfg: if any parent resolves to real_repo
    # (handling OS-level parent symlinks like /var -> /private/var while NOT
    # dereferencing symlinks inside the repo), classify as repository-controlled.
    for parent in abs_cfg.parents:
        try:
            if Path(os.path.realpath(str(parent))) == real_repo:
                rel = abs_cfg.relative_to(parent)
                if rel != Path("."):
                    return rel
        except OSError:
            continue

    # 3. Post-symlink containment check: external symlink targeting inside repo.
    try:
        real_cfg = Path(os.path.realpath(str(abs_cfg)))
        rel = real_cfg.relative_to(real_repo)
        if rel != Path("."):
            return rel
    except (OSError, ValueError):
        pass

    return None


def load_repository_base_config_from_sha(
    repository_path: str | Path,
    base_sha: str,
    *,
    relative_path: str = DEFAULT_CONFIG_FILENAME,
    client: GitClient | None = None,
) -> NotifierYamlConfig | None:
    """Load repository-controlled YAML policy strictly from an immutable base commit SHA."""
    git_client = client if client is not None else GitClient(cwd=repository_path)
    posix_rel = Path(relative_path).as_posix()
    try:
        raw_content = git_client.read_blob_text(
            base_sha,
            posix_rel,
            max_bytes=MAX_CONFIG_FILE_BYTES,
        )
    except GitOutputLimitError as exc:
        raise ConfigurationError(
            "Repository configuration file exceeds maximum allowed size."
        ) from exc
    except GitClientError as exc:
        raise ConfigurationError(
            "Repository configuration path in base commit is invalid."
        ) from exc

    if raw_content is None:
        return None
    return parse_yaml_config(raw_content)


def load_repository_base_config(
    repository_path: str | Path,
    base_branch: str,
    *,
    relative_path: str = DEFAULT_CONFIG_FILENAME,
    client: GitClient | None = None,
) -> NotifierYamlConfig | None:
    """Load repository-controlled YAML policy strictly from the trusted base branch tip.

    Never reads from the untrusted PR head commit or the checked-out working tree.
    """
    git_client = client if client is not None else GitClient(cwd=repository_path)
    try:
        base_sha = git_client.resolve_branch_tip(base_branch)
    except GitRefNotFoundError:
        return None
    except GitClientError:
        return None

    return load_repository_base_config_from_sha(
        repository_path,
        base_sha,
        relative_path=relative_path,
        client=git_client,
    )


def merge_trusted_and_repository_config(
    operator_config: NotifierYamlConfig | None,
    repository_config: NotifierYamlConfig | None,
) -> NotifierYamlConfig | None:
    """Merge operator-trusted config with trusted-base repository config.

    Security invariant: repository config can tighten limits and add non-conflicting
    rules, but can NEVER disable/override operator rules, weaken operator privacy
    settings, override operator notification destinations, or raise limits above
    operator ceilings.
    """
    if operator_config is None:
        return repository_config
    if repository_config is None:
        return operator_config

    merged_limits = operator_config.limits.model_copy(
        update={
            "max_git_output_bytes": min(
                operator_config.limits.max_git_output_bytes,
                repository_config.limits.max_git_output_bytes,
            ),
            "max_changed_files": min(
                operator_config.limits.max_changed_files,
                repository_config.limits.max_changed_files,
            ),
            "max_diff_bytes": min(
                operator_config.limits.max_diff_bytes,
                repository_config.limits.max_diff_bytes,
            ),
            "max_diff_lines": min(
                operator_config.limits.max_diff_lines,
                repository_config.limits.max_diff_lines,
            ),
            "max_report_bytes": min(
                operator_config.limits.max_report_bytes,
                repository_config.limits.max_report_bytes,
            ),
        }
    )

    known_operator_dests = {
        dest.id for dest in operator_config.notifications.destinations
    }
    operator_rule_ids = {rule.id for rule in operator_config.rules}
    merged_rules = list(operator_config.rules)
    for rule in repository_config.rules:
        if rule.id in operator_rule_ids:
            continue
        filtered_dests = tuple(
            dest_id for dest_id in rule.destinations if dest_id in known_operator_dests
        )
        merged_rules.append(rule.model_copy(update={"destinations": filtered_dests}))

    return NotifierYamlConfig(
        version=operator_config.version,
        monitoring=repository_config.monitoring or operator_config.monitoring,
        rules=tuple(merged_rules),
        notifications=operator_config.notifications,
        privacy=operator_config.privacy,
        git=operator_config.git,
        limits=merged_limits,
    )


def resolve_yaml_sources_from_sha(
    repository_path: str | Path,
    base_sha: str,
    *,
    operator_config: NotifierYamlConfig | None = None,
    repo_relative_config: str | None = None,
    client: GitClient | None = None,
) -> ResolvedYamlSources:
    repo_root = Path(repository_path)
    if repo_relative_config is not None:
        repo_cfg = load_repository_base_config_from_sha(
            repo_root,
            base_sha,
            relative_path=repo_relative_config,
            client=client,
        )
        if repo_cfg is None:
            raise ConfigurationError(
                "Configuration file was not found in the trusted base commit."
            )
        return ResolvedYamlSources(
            operator_config=None,
            repository_config=repo_cfg,
            effective_config=repo_cfg,
            source_summary="repository-base",
        )

    repo_cfg = load_repository_base_config_from_sha(
        repo_root,
        base_sha,
        relative_path=DEFAULT_CONFIG_FILENAME,
        client=client,
    )
    if operator_config is not None:
        effective = merge_trusted_and_repository_config(operator_config, repo_cfg)
        summary = (
            "operator-file+repository-base"
            if repo_cfg is not None
            else "operator-file"
        )
        return ResolvedYamlSources(
            operator_config=operator_config,
            repository_config=repo_cfg,
            effective_config=effective,
            source_summary=summary,
        )

    if repo_cfg is None:
        return ResolvedYamlSources(
            operator_config=None,
            repository_config=None,
            effective_config=None,
            source_summary="built-in",
        )
    return ResolvedYamlSources(
        operator_config=None,
        repository_config=repo_cfg,
        effective_config=repo_cfg,
        source_summary="repository-base",
    )


def resolve_yaml_sources(
    repository_path: str | Path,
    base_branch: str,
    *,
    config_path: str | Path | None = None,
    client: GitClient | None = None,
) -> ResolvedYamlSources:
    """Resolve operator and repository-base YAML configs using a base branch name."""
    raw_repo = Path(repository_path)
    probe_client = client if client is not None else GitClient(cwd=raw_repo)
    try:
        worktree_dir = probe_client.worktree_root()
    except GitClientError:
        worktree_dir = os.path.abspath(str(raw_repo))
    repo_root = Path(worktree_dir)
    if client is not None and os.path.abspath(client.cwd or "") == worktree_dir:
        git_client = client
    elif client is not None:
        git_client = GitClient(
            cwd=worktree_dir,
            timeout=client.timeout,
            git_bin=client.git_bin,
            max_output_bytes=client.max_output_bytes,
        )
    else:
        git_client = GitClient(cwd=worktree_dir)

    operator_cfg: NotifierYamlConfig | None = None
    repo_relative_config: str | None = None

    if config_path is not None:
        candidate = Path(config_path)
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        relative_in_repo = _is_path_inside_repo(candidate, repo_root)
        if relative_in_repo is not None:
            repo_relative_config = relative_in_repo.as_posix()
        else:
            operator_cfg = load_yaml_config_file(candidate)

    effective_base = (
        operator_cfg.git.base_branch
        if operator_cfg is not None
        and base_branch == "development"
        and operator_cfg.git.base_branch
        else base_branch
    )
    try:
        base_sha = git_client.resolve_branch_tip(effective_base)
    except GitClientError:
        if repo_relative_config is not None:
            raise ConfigurationError(
                "Configuration file was not found in the trusted base commit."
            )
        if operator_cfg is not None:
            return ResolvedYamlSources(
                operator_config=operator_cfg,
                repository_config=None,
                effective_config=operator_cfg,
                source_summary="operator-file",
            )
        return ResolvedYamlSources(
            operator_config=None,
            repository_config=None,
            effective_config=None,
            source_summary="built-in",
        )

    return resolve_yaml_sources_from_sha(
        repo_root,
        base_sha,
        operator_config=operator_cfg,
        repo_relative_config=repo_relative_config,
        client=git_client,
    )


def resolve_provider_scan_configuration(
    provider_context: ProviderContext,
    *,
    env: Mapping[str, str] | None = None,
    config_path: str | Path | None = None,
    extensions: str | Iterable[str] | None = None,
    detail_enabled: bool | None = None,
    copy_detection: str | None = None,
    rename_threshold: int | None = None,
    copy_threshold: int | None = None,
    max_git_output_bytes: int | None = None,
    max_changed_files: int | None = None,
    max_diff_bytes: int | None = None,
    max_diff_lines: int | None = None,
    max_report_bytes: int | None = None,
    dry_run: bool = False,
    notify: bool | None = None,
    client: GitClient | None = None,
) -> tuple[ScanConfig, PullRequestMetadata, ScanContext, ResolvedYamlSources]:
    """Platform-independent configuration resolver with single immutable ScanContext resolution.

    Precedence (highest -> lowest):
    1. Explicit CLI flags
    2. Trusted environment variables (PR_*, GIT_*)
    3. Explicit operator-trusted YAML (--config outside repo)
    4. Repository-controlled YAML loaded strictly from resolved base_sha
    5. Built-in privacy-first defaults
    """
    source_env = os.environ if env is None else env
    raw_repo_dir = validate_repository_path(provider_context.repository_path)

    # Normalize repository path to actual Git worktree root BEFORE classifying --config
    # or resolving commit refs so subdirectory scans enforce identical trust boundaries.
    env_timeout_raw = source_env.get("GIT_COMMAND_TIMEOUT")
    env_timeout = (
        read_timeout_seconds(env_timeout_raw)
        if env_timeout_raw is not None and str(env_timeout_raw).strip() != ""
        else None
    )
    probe_client = (
        client
        if client is not None
        else GitClient(
            cwd=raw_repo_dir,
            timeout=env_timeout if env_timeout is not None else DEFAULT_TIMEOUT_SECONDS,
        )
    )
    try:
        repo_dir = probe_client.worktree_root()
    except GitClientError as error:
        raise AnalysisError(_format_git_scan_error(error)) from error
    repo_root = Path(repo_dir)

    operator_yaml: NotifierYamlConfig | None = None
    repo_relative_config: str | None = None
    if config_path is not None:
        candidate = Path(config_path)
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        relative_in_repo = _is_path_inside_repo(candidate, repo_root)
        if relative_in_repo is not None:
            repo_relative_config = relative_in_repo.as_posix()
        else:
            operator_yaml = load_yaml_config_file(candidate)

    # Resolve base reference before resolving Git SHAs once.
    if provider_context.base_ref is not None:
        resolved_base_ref = provider_context.base_ref
    elif operator_yaml is not None and operator_yaml.git.base_branch:
        resolved_base_ref = operator_yaml.git.base_branch
    elif provider_context.strict_refs:
        raise ConfigurationError(
            "Missing required base reference (--base) for local provider."
        )
    else:
        resolved_base_ref = "development"

    # Resolve trusted timeout ceiling: env > operator YAML > built-in default.
    if env_timeout is not None:
        trusted_timeout = env_timeout
    elif operator_yaml is not None and operator_yaml.git.command_timeout_seconds is not None:
        trusted_timeout = float(operator_yaml.git.command_timeout_seconds)
    else:
        trusted_timeout = DEFAULT_TIMEOUT_SECONDS

    # Compute trusted limits upfront so GitClient uses configured output limit during ref resolution.
    trusted_limits = ScanLimits.from_env(
        source_env,
        max_git_output_bytes=(
            max_git_output_bytes
            if max_git_output_bytes is not None
            else (
                None
                if source_env.get("GIT_MAX_OUTPUT_BYTES")
                else (
                    operator_yaml.limits.max_git_output_bytes
                    if operator_yaml is not None
                    else DEFAULT_MAX_GIT_OUTPUT_BYTES
                )
            )
        ),
        max_changed_files=(
            max_changed_files
            if max_changed_files is not None
            else (
                None
                if source_env.get("PR_MAX_CHANGED_FILES")
                else (
                    operator_yaml.limits.max_changed_files
                    if operator_yaml is not None
                    else DEFAULT_MAX_CHANGED_FILES
                )
            )
        ),
        max_diff_bytes=(
            max_diff_bytes
            if max_diff_bytes is not None
            else (
                None
                if source_env.get("PR_MAX_DIFF_BYTES")
                else (
                    operator_yaml.limits.max_diff_bytes
                    if operator_yaml is not None
                    else DEFAULT_MAX_DIFF_BYTES
                )
            )
        ),
        max_diff_lines=(
            max_diff_lines
            if max_diff_lines is not None
            else (
                None
                if source_env.get("PR_MAX_DIFF_LINES")
                else (
                    operator_yaml.limits.max_diff_lines
                    if operator_yaml is not None
                    else DEFAULT_MAX_DIFF_LINES
                )
            )
        ),
        max_report_bytes=(
            max_report_bytes
            if max_report_bytes is not None
            else (
                None
                if source_env.get("PR_MAX_REPORT_BYTES")
                else (
                    operator_yaml.limits.max_report_bytes
                    if operator_yaml is not None
                    else DEFAULT_MAX_REPORT_BYTES
                )
            )
        ),
    )

    if client is not None and os.path.abspath(client.cwd or "") == repo_dir:
        git_client = client
    elif client is not None:
        git_client = GitClient(
            cwd=repo_dir,
            timeout=client.timeout,
            git_bin=client.git_bin,
            max_output_bytes=client.max_output_bytes,
        )
    else:
        git_client = GitClient(
            cwd=repo_dir,
            timeout=trusted_timeout,
            max_output_bytes=trusted_limits.max_git_output_bytes,
        )

    # Resolve commit references ONCE into immutable SHAs.
    try:
        if provider_context.strict_refs:
            scan_context = ScanContext.resolve(
                repo_dir,
                resolved_base_ref,
                provider_context.head_ref,
                client=git_client,
            )
        else:
            scan_context = ScanContext.from_branch_scan(
                repo_dir,
                resolved_base_ref,
                provider_context.source_branch_label,
                head_commit=provider_context.head_ref,
                client=git_client,
            )
    except GitClientError as error:
        raise AnalysisError(_format_git_scan_error(error)) from error

    # Load repository YAML strictly from the resolved immutable base_sha.
    yaml_sources = resolve_yaml_sources_from_sha(
        repo_dir,
        scan_context.base_sha,
        operator_config=operator_yaml,
        repo_relative_config=repo_relative_config,
        client=git_client,
    )
    effective_yaml = yaml_sources.effective_config
    repo_yaml = yaml_sources.repository_config

    # Repository YAML may only tighten the Git timeout below trusted ceiling, never raise it.
    resolved_timeout = trusted_timeout
    if repo_yaml is not None and repo_yaml.git.command_timeout_seconds is not None:
        resolved_timeout = min(trusted_timeout, float(repo_yaml.git.command_timeout_seconds))

    # Privacy precedence: CLI > env > operator-trusted YAML > privacy-first default (summary).
    # Repository-controlled YAML can NEVER enable detailed reporting, authors, or commit messages.
    if detail_enabled is not None:
        resolved_detail = detail_enabled
    elif "PR_REPORT_DETAIL" in source_env and str(source_env["PR_REPORT_DETAIL"]).strip() != "":
        resolved_detail = is_detailed_report(env=source_env)
    elif operator_yaml is not None:
        resolved_detail = operator_yaml.privacy.report_mode is ReportMode.DETAILED
    else:
        resolved_detail = False

    if detail_enabled is False:
        resolved_include_authors = False
        resolved_include_commit_messages = False
    elif operator_yaml is not None:
        resolved_include_authors = bool(operator_yaml.privacy.include_authors) and resolved_detail
        resolved_include_commit_messages = bool(operator_yaml.privacy.include_commit_messages)
    else:
        resolved_include_authors = resolved_detail
        resolved_include_commit_messages = resolved_detail

    # Copy detection precedence: CLI > env > YAML > built-in default
    yaml_copy_mode = effective_yaml.git.copy_detection.value if effective_yaml else None
    yaml_rename = effective_yaml.git.rename_threshold if effective_yaml else None
    yaml_copy = effective_yaml.git.copy_threshold if effective_yaml else None

    env_copy_mode = source_env.get("PR_COPY_DETECTION")
    env_rename = source_env.get("PR_RENAME_THRESHOLD")
    env_copy = source_env.get("PR_COPY_THRESHOLD")

    resolved_copy_cfg = CopyDetectionConfig.from_env(
        source_env,
        mode=(
            copy_detection
            if copy_detection is not None
            else (env_copy_mode if env_copy_mode else yaml_copy_mode)
        ),
        rename_threshold=(
            rename_threshold
            if rename_threshold is not None
            else (None if env_rename else yaml_rename)
        ),
        copy_threshold=(
            copy_threshold
            if copy_threshold is not None
            else (None if env_copy else yaml_copy)
        ),
    )

    if repo_yaml is not None:
        resolved_limits = ScanLimits(
            max_git_output_bytes=min(
                trusted_limits.max_git_output_bytes,
                repo_yaml.limits.max_git_output_bytes,
            ),
            max_changed_files=min(
                trusted_limits.max_changed_files,
                repo_yaml.limits.max_changed_files,
            ),
            max_diff_bytes=min(
                trusted_limits.max_diff_bytes,
                repo_yaml.limits.max_diff_bytes,
            ),
            max_diff_lines=min(
                trusted_limits.max_diff_lines,
                repo_yaml.limits.max_diff_lines,
            ),
            max_report_bytes=min(
                trusted_limits.max_report_bytes,
                repo_yaml.limits.max_report_bytes,
            ),
        )
    else:
        resolved_limits = trusted_limits

    path_rules: PathMatchRules | None = None
    if extensions is not None:
        resolved_extensions = parse_extensions(extensions)
    elif effective_yaml is not None:
        path_rules = build_path_match_rules(effective_yaml, operator_config=operator_yaml)
        resolved_extensions = parse_extensions(DEFAULT_EXTENSION)
    else:
        resolved_extensions = parse_extensions(DEFAULT_EXTENSION)

    trusted_hosts = set(provider_context.trusted_hosts)
    if operator_yaml is not None:
        trusted_hosts.update(operator_yaml.privacy.trusted_hosts)

    validated_pr_url = (
        validate_pr_url(provider_context.pr_url, trusted_hosts)
        if provider_context.pr_url
        else None
    )

    operator_rule_ids = (
        frozenset(rule.id for rule in operator_yaml.rules)
        if operator_yaml is not None
        else frozenset()
    )
    operator_global_exclude = (
        operator_yaml.monitoring.exclude
        if operator_yaml is not None and operator_yaml.monitoring is not None
        else ()
    )

    if dry_run:
        notify_enabled = False
    elif notify is not None:
        notify_enabled = bool(notify)
    else:
        notify_enabled = provider_context.default_notify

    base_label = provider_context.base_branch_label or resolved_base_ref
    title = (
        f"Local Git Diff ({base_label}..{provider_context.source_branch_label})"
        if provider_context.provider_name == "local"
        else provider_context.title
    )

    scan_config = ScanConfig(
        repository_path=repo_dir,
        commit_hash=scan_context.head_sha,
        base_branch=base_label,
        source_branch=provider_context.source_branch_label,
        extensions=resolved_extensions,
        detail_enabled=resolved_detail,
        include_authors=resolved_include_authors,
        include_commit_messages=resolved_include_commit_messages,
        git_timeout_seconds=resolved_timeout,
        copy_detection=resolved_copy_cfg,
        limits=resolved_limits,
        path_rules=path_rules,
        policy_config=effective_yaml,
        operator_rule_ids=operator_rule_ids,
        operator_global_exclude=operator_global_exclude,
        dry_run=dry_run,
        notify_enabled=notify_enabled,
        scan_context=scan_context,
    )
    metadata = PullRequestMetadata(
        title=title,
        base_branch=base_label,
        source_branch=provider_context.source_branch_label,
        pr_url=validated_pr_url,
        trusted_hosts=frozenset(trusted_hosts),
    )
    return scan_config, metadata, scan_context, yaml_sources



CONFIG_TEMPLATES: dict[str, str] = {
    "default": """version: 1

monitoring:
  extensions:
    - toml
    - kts
    - gradle
    - pro
  include:
    - "build-logic/**"
  exclude:
    - "**/build/**"
    - "**/.gradle/**"

rules:
  - id: build-and-dependencies
    name: Build and dependency configuration changes
    description: Monitor Gradle, version catalog, and ProGuard files.
    severity: high
    actions:
      - notify
    paths:
      extensions:
        - toml
        - kts
        - gradle
        - pro
      include:
        - "build-logic/**"
      exclude:
        - "**/build/**"
    destinations:
      - config-review-email

notifications:
  destinations:
    - id: config-review-email
      type: email
      smtp_server: smtp.example.com
      smtp_port: 587
      from_address: ci-bot@example.com
      to:
        - config-review@example.com
      cc:
        - engineering-team@example.com
      username_ref: env:SMTP_USERNAME
      password_ref: env:SMTP_PASSWORD

privacy:
  report_mode: summary
  redact_secrets: true
  include_authors: false
  include_commit_messages: false

git:
  base_branch: development
  copy_detection: harder
  rename_threshold: 50
  copy_threshold: 50

limits:
  max_git_output_bytes: 10485760
  max_changed_files: 500
  max_diff_bytes: 2097152
  max_diff_lines: 5000
  max_report_bytes: 524288
""",
    "banking": """version: 1

monitoring:
  include:
    - "security/**"
    - "auth/**"
    - "payments/**"
    - "db/migrations/**"
    - "config/production/**"
  exclude:
    - "**/testdata/**"
    - "**/fixtures/**"

rules:
  - id: payment-and-ledger-controls
    name: Payment, ledger, and cryptography changes
    description: Escalate edits affecting transaction processing, auth, or encryption.
    severity: critical
    actions:
      - notify
      - audit
    paths:
      include:
        - "payments/**"
        - "security/**"
        - "auth/**"
      exclude:
        - "**/testdata/**"
    destinations:
      - security-audit-email
  - id: schema-migrations
    name: Production database migration changes
    severity: high
    actions:
      - notify
    paths:
      include:
        - "db/migrations/**/*.sql"
      extensions:
        - sql
    destinations:
      - dba-review-email

notifications:
  destinations:
    - id: security-audit-email
      type: email
      smtp_server: mail.bank-internal.example
      smtp_port: 587
      from_address: pr-guard@bank-internal.example
      to:
        - appsec-review@bank-internal.example
      cc:
        - compliance-audit@bank-internal.example
      username_ref: env:PR_NOTIFIER_SMTP_USER
      password_ref: env:PR_NOTIFIER_SMTP_PASSWORD
    - id: dba-review-email
      type: email
      smtp_server: mail.bank-internal.example
      smtp_port: 587
      from_address: pr-guard@bank-internal.example
      to:
        - dba-team@bank-internal.example
      username_ref: env:PR_NOTIFIER_SMTP_USER
      password_ref: env:PR_NOTIFIER_SMTP_PASSWORD

privacy:
  report_mode: summary
  redact_secrets: true
  include_authors: false
  include_commit_messages: false
  trusted_hosts:
    - dev.azure.com

git:
  base_branch: main
  copy_detection: harder
  rename_threshold: 50
  copy_threshold: 50

limits:
  max_git_output_bytes: 5242880
  max_changed_files: 200
  max_diff_bytes: 1048576
  max_diff_lines: 2000
  max_report_bytes: 262144
""",
    "mobile": """version: 1

monitoring:
  extensions:
    - toml
    - kts
    - gradle
    - pro
  include:
    - "build-logic/**"
    - "**/AndroidManifest.xml"
    - "ios/**/Info.plist"
    - "ios/Podfile*"
  exclude:
    - "**/build/**"
    - "**/.gradle/**"
    - "ios/Pods/**"

rules:
  - id: android-build-and-proguard
    name: Android build scripts, version catalogs, and R8/ProGuard rules
    severity: high
    actions:
      - notify
    paths:
      extensions:
        - toml
        - kts
        - gradle
        - pro
      include:
        - "build-logic/**"
      exclude:
        - "**/build/**"
    destinations:
      - mobile-platform-email
  - id: app-permissions-and-manifests
    name: AndroidManifest and iOS Info.plist permission changes
    severity: critical
    actions:
      - notify
      - warn
    paths:
      include:
        - "**/AndroidManifest.xml"
        - "ios/**/Info.plist"
        - "ios/Podfile*"
    destinations:
      - mobile-platform-email

notifications:
  destinations:
    - id: mobile-platform-email
      type: email
      smtp_server: smtp.example.com
      smtp_port: 587
      from_address: mobile-ci@example.com
      to:
        - mobile-platform@example.com
      cc:
        - release-engineering@example.com
      username_ref: env:SMTP_USERNAME
      password_ref: env:SMTP_PASSWORD

privacy:
  report_mode: summary
  redact_secrets: true
  include_authors: false
  include_commit_messages: false

git:
  base_branch: development
  copy_detection: harder
  rename_threshold: 50
  copy_threshold: 50

limits:
  max_git_output_bytes: 10485760
  max_changed_files: 500
  max_diff_bytes: 2097152
  max_diff_lines: 5000
  max_report_bytes: 524288
""",
    "backend": """version: 1

monitoring:
  include:
    - "migrations/**"
    - "openapi/**"
    - "proto/**"
    - "src/**/auth/**"
    - "pyproject.toml"
    - "package.json"
    - "go.mod"
  exclude:
    - "**/__snapshots__/**"
    - "**/generated/**"
    - "**/vendor/**"

rules:
  - id: api-contracts-and-schemas
    name: OpenAPI, Protobuf, and database schema changes
    severity: high
    actions:
      - notify
    paths:
      include:
        - "migrations/**"
        - "openapi/**"
        - "proto/**"
      exclude:
        - "**/generated/**"
    destinations:
      - backend-arch-email
  - id: auth-and-dependencies
    name: Authentication middleware and runtime dependency manifests
    severity: critical
    actions:
      - notify
    paths:
      include:
        - "src/**/auth/**"
        - "pyproject.toml"
        - "package.json"
        - "go.mod"
    destinations:
      - backend-arch-email

notifications:
  destinations:
    - id: backend-arch-email
      type: email
      smtp_server: smtp.example.com
      smtp_port: 587
      from_address: backend-ci@example.com
      to:
        - backend-leads@example.com
      username_ref: env:SMTP_USERNAME
      password_ref: env:SMTP_PASSWORD

privacy:
  report_mode: summary
  redact_secrets: true
  include_authors: false
  include_commit_messages: false

git:
  base_branch: main
  copy_detection: modified
  rename_threshold: 50
  copy_threshold: 50

limits:
  max_git_output_bytes: 10485760
  max_changed_files: 400
  max_diff_bytes: 2097152
  max_diff_lines: 4000
  max_report_bytes: 524288
""",
    "devops": """version: 1

monitoring:
  include:
    - "terraform/**"
    - "infra/**"
    - "helm/**"
    - "k8s/**"
    - ".github/workflows/**"
    - "azure-pipelines*.yml"
    - "**/Dockerfile*"
  exclude:
    - "**/.terraform/**"
    - "**/docs/**"

rules:
  - id: infrastructure-as-code
    name: Terraform, Helm, and Kubernetes production manifests
    severity: critical
    actions:
      - notify
      - audit
    paths:
      include:
        - "terraform/**"
        - "infra/**"
        - "helm/**"
        - "k8s/**"
      extensions:
        - tf
        - tfvars
      exclude:
        - "**/.terraform/**"
    destinations:
      - sre-platform-email
  - id: ci-cd-pipelines-and-containers
    name: CI/CD workflows and container build definitions
    severity: high
    actions:
      - notify
    paths:
      include:
        - ".github/workflows/**"
        - "azure-pipelines*.yml"
        - "**/Dockerfile*"
    destinations:
      - sre-platform-email

notifications:
  destinations:
    - id: sre-platform-email
      type: email
      smtp_server: smtp.example.com
      smtp_port: 587
      from_address: sre-bot@example.com
      to:
        - sre-platform@example.com
      cc:
        - secops@example.com
      username_ref: env:SMTP_USERNAME
      password_ref: env:SMTP_PASSWORD

privacy:
  report_mode: summary
  redact_secrets: true
  include_authors: false
  include_commit_messages: false

git:
  base_branch: main
  copy_detection: modified
  rename_threshold: 60
  copy_threshold: 60

limits:
  max_git_output_bytes: 10485760
  max_changed_files: 300
  max_diff_bytes: 2097152
  max_diff_lines: 3000
  max_report_bytes: 524288
""",
}


def render_config_template(template_name: str = "default") -> str:
    key = template_name.strip().lower()
    if key not in CONFIG_TEMPLATES:
        supported = ", ".join(sorted(CONFIG_TEMPLATES))
        raise ConfigurationError(
            f"Unknown template '{template_name}'. Supported templates: {supported}."
        )
    return CONFIG_TEMPLATES[key]
