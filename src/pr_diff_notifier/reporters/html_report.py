from __future__ import annotations

from collections.abc import Iterable

from pr_diff_notifier.core.errors import RenderingError
from pr_diff_notifier.core.models import FileChange, LineChange, PullRequestReport
from pr_diff_notifier.security.privacy import (
    escape_html,
    redact_secrets,
    sanitize_header_value,
    validate_pr_url,
)


def render_html_report(
    report: PullRequestReport,
    trusted_hosts: Iterable[str],
) -> str:
    try:
        return _render_html_report(report, trusted_hosts)
    except RenderingError:
        raise
    except Exception as exc:
        raise RenderingError("Report rendering failed.") from exc


def _render_html_report(
    report: PullRequestReport,
    trusted_hosts: Iterable[str],
) -> str:
    title = escape_html(report.title)
    base_branch = escape_html(report.base_branch)
    safe_url = validate_pr_url(report.pr_url, trusted_hosts)
    if safe_url:
        escaped_url = escape_html(safe_url)
        link_html = f'<a href="{escaped_url}">{escaped_url}</a>'
    else:
        link_html = "PR link not found"

    parts = [
        "<html><body>",
        "<p><b>Pull Request Detected</b></p>",
        f"<p><b>Title:</b> {title}</p>",
        f"<p><b>Base Branch:</b> {base_branch}</p>",
    ]

    if report.detail_enabled and report.commit_message is not None:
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
        parts.append(_render_file_change(file_change, report.detail_enabled))

    parts.append("</ul><p>Best regards,<br>Your CI Bot</p></body></html>")
    return "".join(parts)


def render_subject(base_branch: str, title: str) -> str:
    safe_branch = escape_html(sanitize_header_value(base_branch))
    safe_title = escape_html(sanitize_header_value(title))
    return f"[PR] {safe_branch} - Changes in {safe_title}"


def _render_file_change(file_change: FileChange, detail_enabled: bool) -> str:
    path = escape_html(file_change.path)
    summary = f"{file_change.added_count} added, {file_change.deleted_count} deleted"
    if not detail_enabled:
        return f"<li><b>{path}</b> ({summary})</li>"

    rendered_lines = [_render_line_change(line) for line in file_change.lines]
    details = "<br>".join(rendered_lines)
    return f"<li><b>{path}</b> ({summary})<br>{details}</li>"


def _render_line_change(line: LineChange) -> str:
    content = escape_html(redact_secrets(line.content))
    author = escape_html(line.author) if line.author else ""
    if line.kind == "deleted":
        label = f"Line {line.line_number} Deleted"
        color = "red"
        marker = "🔴"
    else:
        label = f"Line {line.line_number} Added"
        color = "green"
        marker = "🟢"
    if author:
        label = f"{label} by {author}"
    return (
        f'<span style="color: {color};">{marker} {label}:</span> '
        f'<span style="color: black;">{content}</span>'
    )
