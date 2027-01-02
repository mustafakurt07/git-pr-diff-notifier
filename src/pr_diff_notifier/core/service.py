from __future__ import annotations

from collections.abc import Callable, Iterable

from pr_diff_notifier.core.attribution import (
    BlameCache,
    build_entry_author_resolver,
)
from pr_diff_notifier.core.config import (
    CopyDetectionConfig,
    ScanConfig,
    ScanLimits,
)
from pr_diff_notifier.core.diff_analysis import AuthorLookup, parse_unified_diff
from pr_diff_notifier.core.errors import (
    AnalysisError,
    AnalysisLimitError,
    NotificationError,
    PolicyViolationError,
    RenderingError,
)
from pr_diff_notifier.core.git_client import (
    GitClient,
    GitClientError,
    GitMergeBaseError,
    GitNotFoundError,
    GitOutputLimitError,
    GitRefNotFoundError,
    GitRepositoryError,
    GitShallowCloneError,
    GitTimeoutError,
)
from pr_diff_notifier.core.models import (
    ChangedFileEntry,
    DeliveryResult,
    FileChange,
    PullRequestMetadata,
    PullRequestReport,
    ScanOutcome,
)
from pr_diff_notifier.core.scan_context import (
    ScanContext,
    diff_file_against_scan,
    discover_changed_files,
    matches_monitoring_rules,
    scan_commit_messages,
)
from pr_diff_notifier.policies.engine import PolicyEngine, to_report_findings
from pr_diff_notifier.policies.models import PolicyResult, ScanDecision
from pr_diff_notifier.security.sanitized_log import log_error, log_info

BodyRenderer = Callable[[PullRequestReport, Iterable[str]], str]
SubjectRenderer = Callable[[str, str], str]
NotificationSender = Callable[[str, str], DeliveryResult]


def scan_failure_message(error: GitClientError) -> str:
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


def lookup_author(
    file_path: str,
    line_number: int,
    *,
    repository_path: str | None = None,
    client: GitClient | None = None,
    commit_sha: str | None = None,
) -> str:
    git_client = client or GitClient(cwd=repository_path)
    try:
        return git_client.blame_author(file_path, line_number, commit_sha=commit_sha)
    except GitClientError:
        return "Unknown"


def find_file_entry(
    context: ScanContext,
    file_path: str,
    *,
    client: GitClient | None = None,
    copy_detection: CopyDetectionConfig | None = None,
) -> ChangedFileEntry | None:
    git_client = client if client is not None else context.client()
    copy_cfg = copy_detection if copy_detection is not None else CopyDetectionConfig()
    entries = git_client.diff_name_status(
        context.merge_base_sha,
        context.head_sha,
        rename_threshold=copy_cfg.rename_threshold,
        copy_threshold=copy_cfg.copy_threshold,
        copy_detection=copy_cfg.mode,
    )
    for entry in entries:
        if entry.new_path == file_path:
            return entry
    for entry in entries:
        if entry.old_path == file_path:
            return entry
    return None


def _inspect_entry_blob_state(
    context: ScanContext,
    entry: ChangedFileEntry,
    git_client: GitClient,
) -> tuple[bool, bool, bool]:
    """Return (is_binary, has_mode_change, regular_content_changed) from commit-pinned blobs."""
    old_meta = (
        git_client.blob_metadata(context.merge_base_sha, entry.old_path)
        if entry.old_path is not None
        else None
    )
    new_meta = (
        git_client.blob_metadata(context.head_sha, entry.new_path)
        if entry.new_path is not None
        else None
    )

    is_binary = bool(
        (old_meta is not None and old_meta[3]) or (new_meta is not None and new_meta[3])
    )
    old_regular = old_meta is not None and old_meta[0] in ("100644", "100755")
    new_regular = new_meta is not None and new_meta[0] in ("100644", "100755")
    has_mode_change = bool(old_regular and new_regular and old_meta[0] != new_meta[0])
    regular_content_changed = False
    if old_meta is None and new_regular and new_meta[2] > 0:
        regular_content_changed = True
    elif new_meta is None and old_regular and old_meta[2] > 0:
        regular_content_changed = True
    elif (
        old_regular
        and new_regular
        and old_meta[1] != new_meta[1]
        and (old_meta[2] > 0 or new_meta[2] > 0)
    ):
        regular_content_changed = True

    return is_binary, has_mode_change, regular_content_changed


def analyze_changed_file(
    context: ScanContext,
    target: ChangedFileEntry | str,
    *,
    include_authors: bool = True,
    author_lookup: AuthorLookup | None = None,
    blame_cache: BlameCache | None = None,
    client: GitClient | None = None,
    copy_detection: CopyDetectionConfig | None = None,
    max_diff_bytes: int | None = None,
    max_diff_lines: int | None = None,
) -> FileChange | None:
    git_client = client if client is not None else context.client()
    if isinstance(target, str):
        entry = find_file_entry(
            context,
            target,
            client=git_client,
            copy_detection=copy_detection,
        )
        if entry is None:
            return None
    else:
        entry = target

    is_binary, blob_mode_change, regular_content_changed = _inspect_entry_blob_state(
        context,
        entry,
        git_client,
    )
    if is_binary:
        return FileChange(
            path=entry.path,
            lines=(),
            status=entry.status,
            old_path=entry.old_path,
            new_path=entry.new_path,
            similarity=entry.similarity,
            is_binary=True,
            has_mode_change=blob_mode_change,
        )

    effective_diff_limit = (
        min(max_diff_bytes, git_client.max_output_bytes)
        if max_diff_bytes is not None
        else git_client.max_output_bytes
    )
    diff = diff_file_against_scan(
        context,
        entry,
        client=git_client,
        copy_detection=copy_detection,
        max_output_bytes=effective_diff_limit,
    )

    line_resolver = None
    fallback_lookup: AuthorLookup | None = None
    if include_authors:
        if author_lookup is not None:
            fallback_lookup = author_lookup
        else:
            cache = blame_cache if blame_cache is not None else BlameCache()
            line_resolver = build_entry_author_resolver(
                context,
                entry,
                cache,
                client=git_client,
            )

    parsed = parse_unified_diff(
        entry.path,
        diff,
        fallback_lookup,
        line_author_resolver=line_resolver,
        status=entry.status,
        old_path=entry.old_path,
        new_path=entry.new_path,
        similarity=entry.similarity,
        allow_empty=True,
        max_diff_lines=max_diff_lines,
    )
    if parsed is None:
        return None

    # Fail closed if commit-pinned non-binary regular blobs changed but diff output
    # was suppressed or misclassified as binary (e.g., via untrusted git config/attributes).
    if parsed.is_binary or (regular_content_changed and not parsed.lines):
        raise AnalysisError(
            "Unable to scan: diff output could not be trusted for modified text file."
        )

    if blob_mode_change and not parsed.has_mode_change:
        return FileChange(
            path=parsed.path,
            lines=parsed.lines,
            status=parsed.status,
            old_path=parsed.old_path,
            new_path=parsed.new_path,
            similarity=parsed.similarity,
            is_binary=False,
            has_mode_change=True,
        )
    return parsed


def collect_file_changes(
    context: ScanContext,
    changed_files: Iterable[ChangedFileEntry | str],
    *,
    include_authors: bool = True,
    author_lookup: AuthorLookup | None = None,
    blame_cache: BlameCache | None = None,
    client: GitClient | None = None,
    copy_detection: CopyDetectionConfig | None = None,
    limits: ScanLimits | None = None,
) -> tuple[FileChange, ...]:
    git_client = client if client is not None else context.client()
    cache = (
        blame_cache
        if blame_cache is not None
        else (BlameCache() if include_authors and author_lookup is None else None)
    )
    max_diff_bytes = limits.max_diff_bytes if limits is not None else None
    max_total_lines = limits.max_diff_lines if limits is not None else None

    file_changes: list[FileChange] = []
    total_lines = 0
    for target in changed_files:
        remaining_lines = (
            max_total_lines - total_lines
            if max_total_lines is not None
            else None
        )
        try:
            change = analyze_changed_file(
                context,
                target,
                include_authors=include_authors,
                author_lookup=author_lookup,
                blame_cache=cache,
                client=git_client,
                copy_detection=copy_detection,
                max_diff_bytes=max_diff_bytes,
                max_diff_lines=remaining_lines,
            )
        except GitOutputLimitError as error:
            raise AnalysisLimitError(scan_failure_message(error)) from error
        except GitClientError as error:
            raise AnalysisError(scan_failure_message(error)) from error
        if change is not None:
            total_lines += len(change.lines)
            if max_total_lines is not None and total_lines > max_total_lines:
                raise AnalysisLimitError(
                    "Unable to scan: diff size exceeded configured limit."
                )
            file_changes.append(change)
    return tuple(file_changes)


def _build_policy_engine(
    scan_config: ScanConfig,
    policy_engine: PolicyEngine | None,
) -> PolicyEngine | None:
    if policy_engine is not None:
        return policy_engine
    if scan_config.policy_config is not None:
        return PolicyEngine.from_yaml_config(
            scan_config.policy_config,
            operator_rule_ids=scan_config.operator_rule_ids,
            operator_global_exclude=scan_config.operator_global_exclude,
        )
    return None


def _select_scan_entries(
    all_entries: Iterable[ChangedFileEntry],
    scan_config: ScanConfig,
    engine: PolicyEngine | None,
) -> tuple[ChangedFileEntry, ...]:
    """Select files matching optional monitoring filters OR mandatory policy rules.

    Optional monitoring (--extensions / YAML monitoring) is kept separate from
    mandatory policy evaluation so --extensions and repository exclusions can
    never suppress files governed by policy rules.
    """
    selected: list[ChangedFileEntry] = []
    seen: set[tuple[str, str | None, str | None]] = set()
    for entry in all_entries:
        matches_monitoring = (
            scan_config.path_rules.matches_entry(entry)
            if scan_config.path_rules is not None
            else matches_monitoring_rules(entry, scan_config.extensions)
        )
        matches_policy = engine is not None and engine.matches_entry_candidate(entry)
        if matches_monitoring or matches_policy:
            key = (entry.status.value, entry.old_path, entry.new_path)
            if key not in seen:
                seen.add(key)
                selected.append(entry)
    return tuple(selected)


def scan_pull_request(
    scan_config: ScanConfig,
    metadata: PullRequestMetadata,
    *,
    client: GitClient | None = None,
    author_lookup: AuthorLookup | None = None,
    blame_cache: BlameCache | None = None,
    policy_engine: PolicyEngine | None = None,
) -> ScanOutcome:
    engine = _build_policy_engine(scan_config, policy_engine)
    git_client = (
        client
        if client is not None
        else GitClient(
            cwd=scan_config.repository_path,
            timeout=scan_config.git_timeout_seconds,
            max_output_bytes=scan_config.limits.max_git_output_bytes,
        )
    )
    effective_include_authors = (
        scan_config.include_authors
        if scan_config.include_authors is not None
        else scan_config.detail_enabled
    )
    effective_include_commits = (
        scan_config.include_commit_messages
        if scan_config.include_commit_messages is not None
        else scan_config.detail_enabled
    )
    try:
        if isinstance(scan_config.scan_context, ScanContext):
            context = scan_config.scan_context
        else:
            context = ScanContext.from_branch_scan(
                scan_config.repository_path,
                scan_config.base_branch,
                scan_config.source_branch,
                head_commit=scan_config.commit_hash,
                client=git_client,
            )
        all_entries = git_client.diff_name_status(
            context.merge_base_sha,
            context.head_sha,
            rename_threshold=scan_config.copy_detection.rename_threshold,
            copy_threshold=scan_config.copy_detection.copy_threshold,
            copy_detection=scan_config.copy_detection.mode,
        )
        changed_files = _select_scan_entries(all_entries, scan_config, engine)
        if len(changed_files) > scan_config.limits.max_changed_files:
            raise AnalysisLimitError(
                "Unable to scan: changed file count exceeded configured limit."
            )
        if not changed_files:
            policy_result = engine.evaluate(()) if engine is not None else None
            decision = (
                PolicyEngine.decide(
                    policy_result,
                    has_monitored_changes=False,
                    dry_run=scan_config.dry_run or not scan_config.notify_enabled,
                )
                if policy_result is not None
                else None
            )
            return ScanOutcome(
                changed_files=(),
                report=None,
                notification_required=False,
                policy_result=policy_result,
                decision=decision,
            )

        commit_message: str | None = None
        if effective_include_commits:
            messages = scan_commit_messages(context, client=git_client)
            commit_message = messages[0] if messages else "No commit message found"

        file_changes = collect_file_changes(
            context,
            changed_files,
            include_authors=effective_include_authors,
            author_lookup=author_lookup,
            blame_cache=blame_cache,
            client=git_client,
            copy_detection=scan_config.copy_detection,
            limits=scan_config.limits,
        )
    except AnalysisError:
        raise
    except GitOutputLimitError as error:
        raise AnalysisLimitError(scan_failure_message(error)) from error
    except GitClientError as error:
        raise AnalysisError(scan_failure_message(error)) from error

    policy_result: PolicyResult | None = None
    decision: ScanDecision | None = None
    notifications_suppressed = scan_config.dry_run or not scan_config.notify_enabled
    if engine is not None:
        policy_result = engine.evaluate(file_changes)
        decision = PolicyEngine.decide(
            policy_result,
            has_monitored_changes=bool(file_changes),
            dry_run=notifications_suppressed,
        )
        report = PullRequestReport(
            title=metadata.title,
            base_branch=metadata.base_branch,
            pr_url=metadata.pr_url,
            files=file_changes,
            detail_enabled=scan_config.detail_enabled,
            commit_message=commit_message,
            include_authors=effective_include_authors,
            include_commit_messages=effective_include_commits,
            policy_findings=to_report_findings(policy_result),
            overall_severity=(
                policy_result.overall_severity.value
                if policy_result.overall_severity is not None
                else None
            ),
            blocking_violation=policy_result.blocking,
            matched_rule_ids=policy_result.matched_rule_ids,
            routed_destinations=decision.routed_destinations,
        )
        notification_required = decision.should_notify
    else:
        report = PullRequestReport(
            title=metadata.title,
            base_branch=metadata.base_branch,
            pr_url=metadata.pr_url,
            files=file_changes,
            detail_enabled=scan_config.detail_enabled,
            commit_message=commit_message,
            include_authors=effective_include_authors,
            include_commit_messages=effective_include_commits,
        )
        notification_required = bool(file_changes) and not notifications_suppressed

    return ScanOutcome(
        changed_files=changed_files,
        report=report,
        notification_required=notification_required,
        policy_result=policy_result,
        decision=decision,
    )


def _log_scan_summary(outcome: ScanOutcome, *, prefix: str) -> None:
    file_count = len(outcome.report.files) if outcome.report is not None else 0
    decision = outcome.decision
    if isinstance(decision, ScanDecision):
        sev = decision.overall_severity.value if decision.overall_severity else "none"
        rules = ",".join(decision.matched_rule_ids) if decision.matched_rule_ids else "none"
        dests = (
            ",".join(decision.routed_destinations)
            if decision.routed_destinations
            else "default"
        )
        log_info(
            f"{prefix}: files={file_count}, rules={rules}, "
            f"severity={sev}, blocking={decision.blocking}, destinations={dests}"
        )
    else:
        log_info(f"{prefix}: files={file_count}, blocking=False")


def run_scan_workflow(
    scan_config: ScanConfig,
    metadata: PullRequestMetadata,
    *,
    render_body: BodyRenderer,
    render_subject: SubjectRenderer,
    deliver_notification: NotificationSender,
    client: GitClient | None = None,
    author_lookup: AuthorLookup | None = None,
    blame_cache: BlameCache | None = None,
    policy_engine: PolicyEngine | None = None,
) -> DeliveryResult | None:
    outcome = scan_pull_request(
        scan_config,
        metadata,
        client=client,
        author_lookup=author_lookup,
        blame_cache=blame_cache,
        policy_engine=policy_engine,
    )
    decision = outcome.decision if isinstance(outcome.decision, ScanDecision) else None

    if not outcome.changed_files or outcome.report is None:
        if scan_config.dry_run:
            _log_scan_summary(outcome, prefix="Dry-run complete")
        elif not scan_config.notify_enabled:
            _log_scan_summary(outcome, prefix="Scan complete")
        else:
            log_info("No relevant file changes found.")
        return None

    try:
        body = render_body(outcome.report, metadata.trusted_hosts)
        if len(body.encode("utf-8")) > scan_config.limits.max_report_bytes:
            raise RenderingError("Report size exceeded configured limit.")
        subject = render_subject(metadata.base_branch, metadata.title)
    except RenderingError:
        raise
    except Exception as error:
        raise RenderingError("Report rendering failed.") from error

    if scan_config.dry_run:
        _log_scan_summary(outcome, prefix="Dry-run complete")
        if decision is not None and decision.blocking:
            raise PolicyViolationError(decision.reason)
        return None

    if not scan_config.notify_enabled:
        _log_scan_summary(outcome, prefix="Scan complete")
        if decision is not None and decision.blocking:
            raise PolicyViolationError(decision.reason)
        return None

    if not outcome.notification_required:
        if decision is not None and decision.blocking:
            raise PolicyViolationError(decision.reason)
        log_info("No changes in specified file types, no email sent.")
        return None

    delivery_result: DeliveryResult | None = None
    delivery_failed_message: str | None = None
    try:
        delivery_result = deliver_notification(subject, body)
        if not delivery_result.delivered:
            delivery_failed_message = delivery_result.message
    except NotificationError as error:
        delivery_failed_message = error.public_message

    # Exit-code precedence: blocking policy violations (exit 1) must NEVER be
    # hidden by notification delivery failures (exit 4).
    if decision is not None and decision.blocking:
        if delivery_failed_message is not None:
            log_error("Notification delivery failed while enforcing blocking policy.")
        raise PolicyViolationError(decision.reason)

    if delivery_failed_message is not None:
        raise NotificationError(delivery_failed_message)

    return delivery_result
