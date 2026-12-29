from __future__ import annotations

from pr_diff_notifier.providers.azure_devops import (
    AZURE_DEVOPS_DETECT_VARS,
    AzureDevOpsProvider,
    load_azure_devops_scan,
    resolve_azure_devops_configuration,
    validate_azure_devops_environment,
)
from pr_diff_notifier.providers.base import Provider, ProviderContext, ProviderName
from pr_diff_notifier.providers.local import LocalGitProvider
from pr_diff_notifier.providers.registry import resolve_provider_scan, select_provider

__all__ = [
    "AZURE_DEVOPS_DETECT_VARS",
    "AzureDevOpsProvider",
    "LocalGitProvider",
    "Provider",
    "ProviderContext",
    "ProviderName",
    "load_azure_devops_scan",
    "resolve_azure_devops_configuration",
    "resolve_provider_scan",
    "select_provider",
    "validate_azure_devops_environment",
]
