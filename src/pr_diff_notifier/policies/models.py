from __future__ import annotations

from dataclasses import dataclass

from pr_diff_notifier.core.models import FileChangeStatus
from pr_diff_notifier.core.yaml_schema import (
    DestinationType,
    PathMatchConfig,
    RuleAction,
    RuleConditionsConfig,
    RuleConfig,
    RuleSeverity,
)

SEVERITY_RANK: dict[RuleSeverity, int] = {
    RuleSeverity.INFO: 0,
    RuleSeverity.LOW: 1,
    RuleSeverity.MEDIUM: 2,
    RuleSeverity.HIGH: 3,
    RuleSeverity.CRITICAL: 4,
}

ACTION_RANK: dict[RuleAction, int] = {
    RuleAction.AUDIT: 0,
    RuleAction.NOTIFY: 1,
    RuleAction.WARN: 2,
    RuleAction.FAIL: 3,
}


@dataclass(frozen=True)
class PolicyRule:
    """Immutable policy rule reusing the validated YAML schema structures."""

    id: str
    name: str
    paths: PathMatchConfig
    severity: RuleSeverity
    actions: tuple[RuleAction, ...]
    destinations: tuple[str, ...] = ()
    statuses: tuple[FileChangeStatus, ...] = ()
    conditions: RuleConditionsConfig | None = None
    description: str | None = None
    enabled: bool = True
    global_exclude: tuple[str, ...] = ()

    @classmethod
    def from_rule_config(
        cls,
        config: RuleConfig,
        *,
        global_exclude: tuple[str, ...] = (),
    ) -> PolicyRule:
        ordered_actions = tuple(
            sorted(set(config.actions), key=lambda a: (-ACTION_RANK[a], a.value))
        )
        return cls(
            id=config.id,
            name=config.name,
            paths=config.paths,
            severity=config.severity,
            actions=ordered_actions,
            destinations=tuple(dict.fromkeys(config.destinations)),
            statuses=config.statuses,
            conditions=config.conditions,
            description=config.description,
            enabled=config.enabled,
            global_exclude=global_exclude,
        )


@dataclass(frozen=True)
class PolicyFinding:
    rule_id: str
    rule_name: str
    file_path: str
    old_path: str | None
    new_path: str | None
    file_status: FileChangeStatus
    matched_paths: tuple[str, ...]
    severity: RuleSeverity
    actions: tuple[RuleAction, ...]
    primary_action: RuleAction
    blocking: bool
    destinations: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class DestinationRoute:
    destination_id: str
    destination_type: DestinationType
    findings: tuple[PolicyFinding, ...]
    files: tuple[str, ...]
    highest_severity: RuleSeverity | None
    has_blocking: bool


@dataclass(frozen=True)
class PolicyResult:
    evaluated_rules: tuple[str, ...]
    findings: tuple[PolicyFinding, ...]
    overall_severity: RuleSeverity | None
    highest_action: RuleAction | None
    blocking: bool
    blocking_findings: tuple[PolicyFinding, ...]
    routes: tuple[DestinationRoute, ...]
    unrouted_findings: tuple[PolicyFinding, ...]

    @property
    def matched_rule_ids(self) -> tuple[str, ...]:
        seen: list[str] = []
        for finding in self.findings:
            if finding.rule_id not in seen:
                seen.append(finding.rule_id)
        return tuple(seen)


@dataclass(frozen=True)
class ScanDecision:
    exit_code: int
    blocking: bool
    should_notify: bool
    dry_run: bool
    overall_severity: RuleSeverity | None
    highest_action: RuleAction | None
    matched_rule_ids: tuple[str, ...]
    routed_destinations: tuple[str, ...]
    reason: str
