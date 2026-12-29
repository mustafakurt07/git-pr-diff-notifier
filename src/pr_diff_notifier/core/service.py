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
    RenderingError,
)
from pr_diff_notifier.core.git_client import (
    GitClient,
    GitClientError,
    GitMergeBaseError,
    GitOutputLimitError,
    GitRefNotFoundError,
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
    scan_commit_messages,
)
from pr_diff_notifier.security.sanitized_log import log_info

BodyRenderer = Callable[[PullRequestReport, Iterable[str]], str]
SubjectRenderer = Callable[[str, str], str]
NotificationSender = Callable[[str, str], DeliveryResult]


def scan_failure_message(error: GitClientError) -> str:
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

    return parse_unified_diff(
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


def scan_pull_request(
    scan_config: ScanConfig,
    metadata: PullRequestMetadata,
    *,
    client: GitClient | None = None,
    author_lookup: AuthorLookup | None = None,
    blame_cache: BlameCache | None = None,
) -> ScanOutcome:
    git_client = (
        client
        if client is not None
        else GitClient(
            cwd=scan_config.repository_path,
            max_output_bytes=scan_config.limits.max_git_output_bytes,
        )
    )
    try:
        context = ScanContext.from_branch_scan(
            scan_config.repository_path,
            scan_config.base_branch,
            scan_config.source_branch,
            head_commit=scan_config.commit_hash,
            client=git_client,
        )
        changed_files = tuple(
            discover_changed_files(
                context,
                scan_config.extensions,
                client=git_client,
                copy_detection=scan_config.copy_detection,
                path_rules=scan_config.path_rules,
            )
        )
        if len(changed_files) > scan_config.limits.max_changed_files:
            raise AnalysisLimitError(
                "Unable to scan: changed file count exceeded configured limit."
            )
        if not changed_files:
            return ScanOutcome(
                changed_files=(),
                report=None,
                notification_required=False,
            )

        commit_message: str | None = None
        if scan_config.detail_enabled:
            messages = scan_commit_messages(context, client=git_client)
            commit_message = messages[0] if messages else "No commit message found"

        file_changes = collect_file_changes(
            context,
            changed_files,
            include_authors=scan_config.detail_enabled,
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

    report = PullRequestReport(
        title=metadata.title,
        base_branch=metadata.base_branch,
        pr_url=metadata.pr_url,
        files=file_changes,
        detail_enabled=scan_config.detail_enabled,
        commit_message=commit_message,
    )
    return ScanOutcome(
        changed_files=changed_files,
        report=report,
        notification_required=bool(file_changes),
    )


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
) -> DeliveryResult | None:
    outcome = scan_pull_request(
        scan_config,
        metadata,
        client=client,
        author_lookup=author_lookup,
        blame_cache=blame_cache,
    )
    if not outcome.changed_files or outcome.report is None:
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

    if not outcome.notification_required:
        log_info("No changes in specified file types, no email sent.")
        return None

    result = deliver_notification(subject, body)
    if not result.delivered:
        raise NotificationError(result.message)
    return result
