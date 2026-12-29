from __future__ import annotations

from collections.abc import Callable, Iterable

from pr_diff_notifier.core.config import ScanConfig
from pr_diff_notifier.core.diff_analysis import AuthorLookup, parse_unified_diff
from pr_diff_notifier.core.errors import (
    AnalysisError,
    NotificationError,
    RenderingError,
)
from pr_diff_notifier.core.git_client import (
    GitClient,
    GitClientError,
    GitMergeBaseError,
    GitRefNotFoundError,
    GitShallowCloneError,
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
    return "Unable to scan: git operation failed."


def lookup_author(
    file_path: str,
    line_number: int,
    *,
    repository_path: str | None = None,
    client: GitClient | None = None,
) -> str:
    git_client = client or GitClient(cwd=repository_path)
    try:
        return git_client.blame_author(file_path, line_number)
    except GitClientError:
        return "Unknown"


def find_file_entry(
    context: ScanContext,
    file_path: str,
) -> ChangedFileEntry | None:
    entries = context.client().diff_name_status(
        context.merge_base_sha,
        context.head_sha,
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
) -> FileChange | None:
    if isinstance(target, str):
        entry = find_file_entry(context, target)
        if entry is None:
            return None
    else:
        entry = target

    diff = diff_file_against_scan(context, entry)
    if not include_authors:
        resolved_lookup: AuthorLookup | None = None
    elif author_lookup is not None:
        resolved_lookup = author_lookup
    else:
        git_client = context.client()

        def resolved_lookup(path: str, line_number: int) -> str:
            return lookup_author(path, line_number, client=git_client)

    return parse_unified_diff(
        entry.path,
        diff,
        resolved_lookup,
        status=entry.status,
        old_path=entry.old_path,
        new_path=entry.new_path,
        similarity=entry.similarity,
        allow_empty=True,
    )


def collect_file_changes(
    context: ScanContext,
    changed_files: Iterable[ChangedFileEntry | str],
    *,
    include_authors: bool = True,
    author_lookup: AuthorLookup | None = None,
) -> tuple[FileChange, ...]:
    file_changes: list[FileChange] = []
    for target in changed_files:
        try:
            change = analyze_changed_file(
                context,
                target,
                include_authors=include_authors,
                author_lookup=author_lookup,
            )
        except GitClientError as error:
            raise AnalysisError("Diff failed") from error
        if change is not None:
            file_changes.append(change)
    return tuple(file_changes)


def scan_pull_request(
    scan_config: ScanConfig,
    metadata: PullRequestMetadata,
    *,
    client: GitClient | None = None,
    author_lookup: AuthorLookup | None = None,
) -> ScanOutcome:
    try:
        context = ScanContext.from_branch_scan(
            scan_config.repository_path,
            scan_config.base_branch,
            scan_config.source_branch,
            head_commit=scan_config.commit_hash,
            client=client,
        )
        changed_files = tuple(discover_changed_files(context, scan_config.extensions))
        messages = scan_commit_messages(context)
        commit_message = messages[0] if messages else "No commit message found"
        file_changes = collect_file_changes(
            context,
            changed_files,
            include_authors=scan_config.detail_enabled,
            author_lookup=author_lookup,
        )
    except GitClientError as error:
        raise AnalysisError(scan_failure_message(error)) from error

    if not changed_files:
        return ScanOutcome(
            changed_files=(),
            report=None,
            notification_required=False,
        )

    report = PullRequestReport(
        title=metadata.title,
        base_branch=metadata.base_branch,
        pr_url=metadata.pr_url,
        files=file_changes,
        detail_enabled=scan_config.detail_enabled,
        commit_message=commit_message if scan_config.detail_enabled else None,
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
) -> DeliveryResult | None:
    outcome = scan_pull_request(
        scan_config,
        metadata,
        client=client,
        author_lookup=author_lookup,
    )
    if not outcome.changed_files or outcome.report is None:
        log_info("No relevant file changes found.")
        return None

    try:
        body = render_body(outcome.report, metadata.trusted_hosts)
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
