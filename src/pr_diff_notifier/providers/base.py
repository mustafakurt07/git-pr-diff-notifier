from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Protocol, runtime_checkable

from pr_diff_notifier.core.models import ProviderContext


class ProviderName(str, Enum):
    LOCAL = "local"
    AZURE_DEVOPS = "azure-devops"
    AUTO = "auto"


@runtime_checkable
class Provider(Protocol):
    """Minimal typed contract for platform/CI diff providers."""

    name: str

    def detect(
        self,
        env: Mapping[str, str],
        *,
        base_ref: str | None = None,
        head_ref: str | None = None,
    ) -> bool: ...

    def resolve_context(
        self,
        env: Mapping[str, str],
        *,
        repository_path: str | None = None,
        base_ref: str | None = None,
        head_ref: str | None = None,
        source_branch: str | None = None,
    ) -> ProviderContext: ...


__all__ = ["Provider", "ProviderContext", "ProviderName"]
