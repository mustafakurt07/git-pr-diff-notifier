from __future__ import annotations

from collections.abc import Mapping

from pr_diff_notifier.core.config import validate_repository_path
from pr_diff_notifier.core.errors import ConfigurationError
from pr_diff_notifier.core.models import ProviderContext


class LocalGitProvider:
    """Platform-independent local Git provider requiring no hosting environment."""

    name = "local"

    def detect(
        self,
        env: Mapping[str, str],
        *,
        base_ref: str | None = None,
        head_ref: str | None = None,
    ) -> bool:
        return base_ref is not None or head_ref is not None

    def resolve_context(
        self,
        env: Mapping[str, str],
        *,
        repository_path: str | None = None,
        base_ref: str | None = None,
        head_ref: str | None = None,
        source_branch: str | None = None,
    ) -> ProviderContext:
        repo_dir = validate_repository_path(
            repository_path if repository_path is not None else "."
        )
        resolved_base = base_ref.strip() if base_ref is not None else None
        if base_ref is not None and not resolved_base:
            raise ConfigurationError("Base reference cannot be empty.")

        resolved_head = (
            head_ref.strip()
            if head_ref is not None
            else (source_branch.strip() if source_branch is not None else "HEAD")
        )
        if not resolved_head:
            raise ConfigurationError("Head reference cannot be empty.")

        title_base = resolved_base or "base"
        return ProviderContext(
            provider_name=self.name,
            repository_path=repo_dir,
            base_ref=resolved_base,
            head_ref=resolved_head,
            base_branch_label=resolved_base,
            source_branch_label=resolved_head,
            title=f"Local Git Diff ({title_base}..{resolved_head})",
            pr_url=None,
            trusted_hosts=frozenset(),
            strict_refs=True,
            default_notify=False,
        )
