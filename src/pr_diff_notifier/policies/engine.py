from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from pr_diff_notifier.core.errors import (
    EXIT_POLICY_VIOLATION,
    EXIT_SUCCESS,
    ConfigurationError,
)
from pr_diff_notifier.core.models import (
    FileChange,
    FileChangeStatus,
    ReportPolicyFinding,
)
from pr_diff_notifier.core.yaml_schema import (
    DestinationConfig,
    NotifierYamlConfig,
    PathMatchConfig,
    RuleAction,
    RuleConditionsConfig,
    RuleSeverity,
    match_glob_pattern,
)
from pr_diff_notifier.policies.models import (
    ACTION_RANK,
    SEVERITY_RANK,
    DestinationRoute,
    PolicyFinding,
    PolicyResult,
    PolicyRule,
    ScanDecision,
)

_NOTIFYING_ACTIONS = frozenset({RuleAction.NOTIFY, RuleAction.WARN, RuleAction.FAIL})


def _candidate_paths(file_change: FileChange) -> tuple[str, ...]:
    paths: list[str] = []
    if file_change.old_path is not None:
        paths.append(file_change.old_path)
    if file_change.new_path is not None and file_change.new_path not in paths:
        paths.append(file_change.new_path)
    if not paths and file_change.path:
        paths.append(file_change.path)
    return tuple(paths)


def _matches_extension(path: str, extensions: tuple[str, ...]) -> bool:
    if not extensions:
        return False
    basename = path.rsplit("/", 1)[-1].lower()
    for raw in extensions:
        ext = raw.strip().lstrip(".").lower()
        if not ext:
            continue
        suffix = f".{ext}"
        if basename.endswith(suffix) and len(basename) > len(suffix):
            return True
    return False


def _matches_path_config(
    path: str,
    path_config: PathMatchConfig,
    global_exclude: tuple[str, ...],
) -> bool:
    if any(match_glob_pattern(path, pat) for pat in global_exclude):
        return False
    if any(match_glob_pattern(path, pat) for pat in path_config.exclude):
        return False
    if any(match_glob_pattern(path, pat) for pat in path_config.include):
        return True
    return _matches_extension(path, path_config.extensions)


def _conditions_satisfied(
    file_change: FileChange,
    conditions: RuleConditionsConfig | None,
) -> tuple[bool, list[str]]:
    if conditions is None:
        return True, []

    notes: list[str] = []
    if conditions.binary_only is not None:
        if file_change.is_binary is not conditions.binary_only:
            return False, []
        notes.append("binary file" if conditions.binary_only else "text file")

    if conditions.mode_change_only is not None:
        if file_change.has_mode_change is not conditions.mode_change_only:
            return False, []
        notes.append("mode changed" if conditions.mode_change_only else "mode unchanged")

    if conditions.min_changed_lines is not None:
        changed = file_change.added_count + file_change.deleted_count
        if changed < conditions.min_changed_lines:
            return False, []
        notes.append(f"{changed} changed lines >= {conditions.min_changed_lines}")

    return True, notes


def _build_finding_reason(
    rule: PolicyRule,
    file_change: FileChange,
    matched_paths: tuple[str, ...],
    condition_notes: list[str],
) -> str:
    if (
        file_change.status in (FileChangeStatus.RENAMED, FileChangeStatus.COPIED)
        and file_change.old_path
        and file_change.new_path
        and file_change.old_path != file_change.new_path
    ):
        target_desc = f"{file_change.old_path} -> {file_change.new_path}"
    else:
        target_desc = file_change.path

    matched_desc = ", ".join(matched_paths)
    details = [f"status={file_change.status.label}", f"matched={matched_desc}"]
    if file_change.is_binary and "binary file" not in condition_notes:
        details.append("binary file")
    if file_change.has_mode_change and "mode changed" not in condition_notes:
        details.append("mode changed")
    details.extend(condition_notes)
    return f"{rule.name} matched '{target_desc}' ({'; '.join(details)})."


class PolicyEngine:
    """Pure, deterministic enterprise policy evaluation engine.

    Independent of Git subprocesses, CLI, SMTP, and external integrations.
    """

    def __init__(
        self,
        rules: Sequence[PolicyRule],
        *,
        trusted_destinations: Mapping[str, DestinationConfig] | None = None,
        global_exclude: tuple[str, ...] = (),
    ) -> None:
        self._trusted_destinations: dict[str, DestinationConfig] = dict(
            trusted_destinations or {}
        )
        self._global_exclude = tuple(global_exclude)
        self._rules = self._validate_and_normalize_rules(rules)

    @classmethod
    def from_yaml_config(
        cls,
        config: NotifierYamlConfig,
        *,
        operator_rule_ids: frozenset[str] = frozenset(),
        operator_global_exclude: tuple[str, ...] = (),
    ) -> PolicyEngine:
        repo_global_exclude = (
            config.monitoring.exclude if config.monitoring is not None else ()
        )
        rules: list[PolicyRule] = []
        for rule_cfg in config.rules:
            rule_global_exclude = (
                operator_global_exclude
                if rule_cfg.id in operator_rule_ids
                else repo_global_exclude
            )
            rules.append(
                PolicyRule.from_rule_config(
                    rule_cfg,
                    global_exclude=rule_global_exclude,
                )
            )
        destinations = {
            dest.id: dest for dest in config.notifications.destinations
        }
        return cls(
            rules,
            trusted_destinations=destinations,
            global_exclude=(),
        )

    def _validate_and_normalize_rules(
        self,
        rules: Sequence[PolicyRule],
    ) -> tuple[PolicyRule, ...]:
        seen_ids: set[str] = set()
        validated: list[PolicyRule] = []

        for rule in rules:
            if rule.id in seen_ids:
                raise ConfigurationError(f"Duplicate policy rule id: '{rule.id}'.")
            seen_ids.add(rule.id)

            if rule.severity not in SEVERITY_RANK:
                raise ConfigurationError(
                    f"Unsupported severity '{rule.severity}' in rule '{rule.id}'."
                )
            if not rule.actions:
                raise ConfigurationError(
                    f"Policy rule '{rule.id}' must define at least one action."
                )
            for action in rule.actions:
                if action not in ACTION_RANK:
                    raise ConfigurationError(
                        f"Unsupported action '{action}' in rule '{rule.id}'."
                    )
            for status in rule.statuses:
                if not isinstance(status, FileChangeStatus):
                    raise ConfigurationError(
                        f"Unsupported status filter '{status}' in rule '{rule.id}'."
                    )
            if rule.enabled:
                for dest_id in rule.destinations:
                    if dest_id not in self._trusted_destinations:
                        raise ConfigurationError(
                            f"Rule '{rule.id}' references unknown destination '{dest_id}'."
                        )
            validated.append(rule)

        return tuple(validated)

    @property
    def rules(self) -> tuple[PolicyRule, ...]:
        return self._rules

    def matches_entry_candidate(self, entry: object) -> bool:
        """Return True if any enabled policy rule could match this ChangedFileEntry.

        Used to keep mandatory policy evaluation completely independent of optional
        monitoring filters (--extensions) and repository exclusions.
        """
        status = getattr(entry, "status", None)
        candidates = getattr(entry, "candidate_paths", ())
        for rule in self._rules:
            if not rule.enabled:
                continue
            if rule.statuses and status not in rule.statuses:
                continue
            combined_exclude = self._global_exclude + rule.global_exclude
            if any(
                _matches_path_config(candidate, rule.paths, combined_exclude)
                for candidate in candidates
            ):
                return True
        return False

    def evaluate(self, file_changes: Iterable[FileChange]) -> PolicyResult:
        enabled_rules = tuple(rule for rule in self._rules if rule.enabled)
        evaluated_rule_ids = tuple(rule.id for rule in enabled_rules)

        deduped_findings: dict[
            tuple[str, str, str | None, str | None, FileChangeStatus], PolicyFinding
        ] = {}

        for file_change in file_changes:
            candidates = _candidate_paths(file_change)
            for rule in enabled_rules:
                if rule.statuses and file_change.status not in rule.statuses:
                    continue

                ok_conditions, condition_notes = _conditions_satisfied(
                    file_change,
                    rule.conditions,
                )
                if not ok_conditions:
                    continue

                combined_exclude = self._global_exclude + rule.global_exclude
                matched_paths = tuple(
                    candidate
                    for candidate in candidates
                    if _matches_path_config(candidate, rule.paths, combined_exclude)
                )
                if not matched_paths:
                    continue

                ordered_actions = tuple(
                    sorted(set(rule.actions), key=lambda a: (-ACTION_RANK[a], a.value))
                )
                primary_action = ordered_actions[0]
                blocking = RuleAction.FAIL in ordered_actions

                resolved_dests = tuple(
                    sorted(
                        {
                            dest_id
                            for dest_id in rule.destinations
                            if dest_id in self._trusted_destinations
                            and self._trusted_destinations[dest_id].enabled
                        }
                    )
                )
                reason = _build_finding_reason(
                    rule,
                    file_change,
                    matched_paths,
                    condition_notes,
                )

                finding_key = (
                    rule.id,
                    file_change.path,
                    file_change.old_path,
                    file_change.new_path,
                    file_change.status,
                )
                if finding_key not in deduped_findings:
                    deduped_findings[finding_key] = PolicyFinding(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        file_path=file_change.path,
                        old_path=file_change.old_path,
                        new_path=file_change.new_path,
                        file_status=file_change.status,
                        matched_paths=matched_paths,
                        severity=rule.severity,
                        actions=ordered_actions,
                        primary_action=primary_action,
                        blocking=blocking,
                        destinations=resolved_dests,
                        reason=reason,
                    )

        sorted_findings = tuple(
            sorted(
                deduped_findings.values(),
                key=lambda item: (
                    -SEVERITY_RANK[item.severity],
                    -ACTION_RANK[item.primary_action],
                    item.rule_id,
                    item.file_path,
                    item.old_path or "",
                ),
            )
        )

        overall_severity = (
            max(
                (item.severity for item in sorted_findings),
                key=lambda sev: SEVERITY_RANK[sev],
            )
            if sorted_findings
            else None
        )
        highest_action = (
            max(
                (item.primary_action for item in sorted_findings),
                key=lambda act: ACTION_RANK[act],
            )
            if sorted_findings
            else None
        )
        blocking_findings = tuple(item for item in sorted_findings if item.blocking)
        blocking = bool(blocking_findings)

        routes, unrouted = self._group_routes(sorted_findings)

        return PolicyResult(
            evaluated_rules=evaluated_rule_ids,
            findings=sorted_findings,
            overall_severity=overall_severity,
            highest_action=highest_action,
            blocking=blocking,
            blocking_findings=blocking_findings,
            routes=routes,
            unrouted_findings=unrouted,
        )

    def _group_routes(
        self,
        findings: tuple[PolicyFinding, ...],
    ) -> tuple[tuple[DestinationRoute, ...], tuple[PolicyFinding, ...]]:
        grouped: dict[str, list[PolicyFinding]] = {}
        unrouted: list[PolicyFinding] = []

        for finding in findings:
            if not finding.destinations:
                unrouted.append(finding)
                continue
            for dest_id in finding.destinations:
                bucket = grouped.setdefault(dest_id, [])
                if finding not in bucket:
                    bucket.append(finding)

        routes: list[DestinationRoute] = []
        for dest_id in sorted(grouped):
            dest_cfg = self._trusted_destinations[dest_id]
            dest_findings = tuple(grouped[dest_id])
            files = tuple(dict.fromkeys(item.file_path for item in dest_findings))
            highest_sev = (
                max(
                    (item.severity for item in dest_findings),
                    key=lambda sev: SEVERITY_RANK[sev],
                )
                if dest_findings
                else None
            )
            routes.append(
                DestinationRoute(
                    destination_id=dest_id,
                    destination_type=dest_cfg.type,
                    findings=dest_findings,
                    files=files,
                    highest_severity=highest_sev,
                    has_blocking=any(item.blocking for item in dest_findings),
                )
            )
        return tuple(routes), tuple(unrouted)

    @staticmethod
    def decide(
        result: PolicyResult,
        *,
        has_monitored_changes: bool,
        dry_run: bool = False,
    ) -> ScanDecision:
        exit_code = EXIT_POLICY_VIOLATION if result.blocking else EXIT_SUCCESS

        if dry_run:
            should_notify = False
        elif result.findings:
            should_notify = any(
                action in _NOTIFYING_ACTIONS
                for finding in result.findings
                for action in finding.actions
            )
        else:
            should_notify = has_monitored_changes

        routed_destinations = tuple(route.destination_id for route in result.routes)

        if result.blocking:
            sev_text = result.overall_severity.value if result.overall_severity else "unknown"
            reason = (
                f"Blocking policy violation: {len(result.blocking_findings)} "
                f"blocking finding(s) matched (overall severity: {sev_text})."
            )
        elif result.findings:
            sev_text = result.overall_severity.value if result.overall_severity else "unknown"
            reason = (
                f"Policy evaluation completed with {len(result.findings)} "
                f"non-blocking finding(s) (overall severity: {sev_text})."
            )
        elif has_monitored_changes:
            reason = "Monitored file changes detected with no policy violations."
        else:
            reason = "No relevant file changes found."

        return ScanDecision(
            exit_code=exit_code,
            blocking=result.blocking,
            should_notify=should_notify,
            dry_run=dry_run,
            overall_severity=result.overall_severity,
            highest_action=result.highest_action,
            matched_rule_ids=result.matched_rule_ids,
            routed_destinations=routed_destinations,
            reason=reason,
        )


def to_report_findings(result: PolicyResult) -> tuple[ReportPolicyFinding, ...]:
    return tuple(
        ReportPolicyFinding(
            rule_id=finding.rule_id,
            rule_name=finding.rule_name,
            file_path=finding.file_path,
            severity=finding.severity.value,
            action=finding.primary_action.value,
            blocking=finding.blocking,
            reason=finding.reason,
            destinations=finding.destinations,
        )
        for finding in result.findings
    )
