from __future__ import annotations

from collections.abc import Iterable

from pr_diff_notifier.core.errors import RenderingError
from pr_diff_notifier.core.models import (
    FileChange,
    FileChangeStatus,
    LineChange,
    PullRequestReport,
    ReportPolicyFinding,
)
from pr_diff_notifier.security.privacy import (
    escape_html,
    redact_multiline_lines,
    redact_secrets,
    sanitize_header_value,
    validate_pr_url,
)


def render_html_report(
    report: PullRequestReport,
    trusted_hosts: Iterable[str],
    *,
    max_report_bytes: int | None = None,
) -> str:
    try:
        rendered = _render_html_report(report, trusted_hosts)
    except RenderingError:
        raise
    except Exception as exc:
        raise RenderingError("Report rendering failed.") from exc

    if max_report_bytes is not None and len(rendered.encode("utf-8")) > max_report_bytes:
        raise RenderingError("Report size exceeded configured limit.")
    return rendered


def _render_html_report(
    report: PullRequestReport,
    trusted_hosts: Iterable[str],
) -> str:
    title = escape_html(redact_secrets(report.title))
    base_branch = escape_html(redact_secrets(report.base_branch))
    safe_url = validate_pr_url(report.pr_url, trusted_hosts)
    if safe_url:
        escaped_url = escape_html(safe_url)
        link_html = f'<a href="{escaped_url}">{escaped_url}</a>'
    else:
        link_html = "PR link not found"

    include_commits = (
        report.include_commit_messages
        if report.include_commit_messages is not None
        else report.detail_enabled
    )
    include_authors = (
        report.include_authors
        if report.include_authors is not None
        else report.detail_enabled
    )

    parts = [
        "<html><body>",
        "<p><b>Pull Request Detected</b></p>",
        f"<p><b>Title:</b> {title}</p>",
        f"<p><b>Base Branch:</b> {base_branch}</p>",
    ]

    if include_commits and report.commit_message is not None:
        commit_message = escape_html(redact_secrets(report.commit_message))
        parts.append(f"<p><b>Commit Message:</b> {commit_message}</p>")

    parts.extend(
        [
            f"<p><b>Link:</b> {link_html}</p>",
            "<hr>",
            "<b>Changed Files:</b><ul>",
        ]
    )

    for file_change in report.files:
        parts.append(
            _render_file_change(
                file_change,
                report.detail_enabled,
                include_authors=include_authors,
            )
        )

    parts.append("</ul>")

    if report.policy_findings:
        parts.append(_render_policy_section(report))

    parts.append("<p>Best regards,<br>Your CI Bot</p></body></html>")
    return "".join(parts)


def render_subject(base_branch: str, title: str) -> str:
    safe_branch = escape_html(sanitize_header_value(redact_secrets(base_branch)))
    safe_title = escape_html(sanitize_header_value(redact_secrets(title)))
    return f"[PR] {safe_branch} - Changes in {safe_title}"


def _render_policy_section(report: PullRequestReport) -> str:
    severity_label = escape_html(report.overall_severity or "none")
    enforcement_label = "BLOCKING" if report.blocking_violation else "NON-BLOCKING"
    rule_ids = escape_html(", ".join(redact_secrets(item) for item in report.matched_rule_ids))

    section = [
        "<hr>",
        "<p><b>Policy Evaluation</b></p>",
        f"<p><b>Overall Severity:</b> {severity_label}</p>",
        f"<p><b>Enforcement:</b> {enforcement_label}</p>",
        f"<p><b>Matched Rules:</b> {rule_ids}</p>",
    ]
    if report.routed_destinations:
        destinations = escape_html(
            ", ".join(redact_secrets(item) for item in report.routed_destinations)
        )
        section.append(f"<p><b>Routed Destinations:</b> {destinations}</p>")

    section.append("<ul>")
    for finding in report.policy_findings:
        section.append(_render_policy_finding(finding))
    section.append("</ul>")
    return "".join(section)


def _render_policy_finding(finding: ReportPolicyFinding) -> str:
    severity = escape_html(finding.severity.upper())
    action = escape_html(finding.action.upper())
    rule_id = escape_html(redact_secrets(finding.rule_id))
    reason = escape_html(redact_secrets(finding.reason))
    return f"<li><b>[{severity} | {action}] {rule_id}</b> — {reason}</li>"


def _format_file_path(file_change: FileChange) -> str:
    if (
        file_change.status in (FileChangeStatus.RENAMED, FileChangeStatus.COPIED)
        and file_change.old_path is not None
        and file_change.new_path is not None
        and file_change.old_path != file_change.new_path
    ):
        old_safe = escape_html(redact_secrets(file_change.old_path))
        new_safe = escape_html(redact_secrets(file_change.new_path))
        return f"{old_safe} → {new_safe}"
    return escape_html(redact_secrets(file_change.path))


def _format_file_summary(file_change: FileChange) -> str:
    status_label = file_change.status.label
    if file_change.similarity is not None:
        status_label = f"{status_label} {file_change.similarity}%"

    parts = [status_label]
    if file_change.is_binary:
        parts.append("binary file")
    if file_change.has_mode_change:
        parts.append("mode changed")
    parts.append(f"{file_change.added_count} added, {file_change.deleted_count} deleted")
    if not file_change.lines and not file_change.is_binary and not file_change.has_mode_change:
        parts.append("no text diff")
    return "; ".join(parts)


def _render_file_change(
    file_change: FileChange,
    detail_enabled: bool,
    *,
    include_authors: bool = True,
) -> str:
    display_path = _format_file_path(file_change)
    summary = _format_file_summary(file_change)
    if not detail_enabled or not file_change.lines:
        return f"<li><b>{display_path}</b> ({summary})</li>"

    redacted_contents = redact_multiline_lines(
        [(line.kind, line.content) for line in file_change.lines]
    )
    rendered_lines = [
        _render_line_change(
            line,
            redacted_content=redacted_content,
            include_author=include_authors,
        )
        for line, redacted_content in zip(file_change.lines, redacted_contents, strict=True)
    ]
    details = "<br>".join(rendered_lines)
    return f"<li><b>{display_path}</b> ({summary})<br>{details}</li>"


def _render_line_change(
    line: LineChange,
    *,
    redacted_content: str | None = None,
    include_author: bool = True,
) -> str:
    raw_content = redacted_content if redacted_content is not None else redact_secrets(line.content)
    content = escape_html(raw_content)
    author = (
        escape_html(redact_secrets(line.author))
        if include_author and line.author
        else ""
    )
    if line.kind == "deleted":
        label = f"Line {line.line_number} Deleted"
        if author:
            label = f"{label} (previously authored by {author})"
        color = "red"
        marker = "🔴"
    else:
        label = f"Line {line.line_number} Added"
        if author:
            label = f"{label} by {author}"
        color = "green"
        marker = "🟢"
    return (
        f'<span style="color: {color};">{marker} {label}:</span> '
        f'<span style="color: black;">{content}</span>'
    )
