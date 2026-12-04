"""Deterministic adaptation of explicitly confirmed 3D fields.

Mappings are injected by trusted application configuration. This module does
not infer catalog semantics, component IDs, quantities, dimensions, or defaults.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .schemas import (
    AdaptationResult,
    ApprovedAdaptationMapping,
    CheckName,
    CheckResult,
    CheckStatus,
    ClarificationRequest,
    EvidenceRecord,
    EvidenceSource,
    RevisionFeedback,
    ValidationCase,
    ValidationRequest,
    _seal_check_result,
)


def _read_path(root: dict[str, Any], path: str) -> tuple[bool, Any]:
    current: Any = root
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def adapt_three_d_inputs(
    configuration: dict[str, Any] | None,
    provenance: dict[str, str],
    mappings: list[ApprovedAdaptationMapping],
    existing_requests: list[dict[str, Any]],
) -> AdaptationResult:
    """Apply exact server-approved field mappings and preserve existing choices."""
    if not configuration:
        return AdaptationResult(status="incomplete", unresolved_fields=["three_d_configuration"])
    if not mappings:
        return AdaptationResult(status="incomplete", unresolved_fields=["approved_adaptation_mappings"])

    requests = [dict(item) for item in existing_requests]
    unresolved: list[str] = []
    conflicts: list[str] = []
    seen_mapping_ids: set[str] = set()
    for mapping in mappings:
        if mapping.mapping_id in seen_mapping_ids:
            conflicts.append(f"duplicate_mapping:{mapping.mapping_id}")
            continue
        seen_mapping_ids.add(mapping.mapping_id)
        exists, source_value = _read_path(configuration, mapping.source_path)
        if not exists:
            unresolved.append(mapping.source_path)
            continue
        if provenance.get(mapping.source_path) != "explicit":
            unresolved.append(mapping.source_path)
            continue
        if source_value != mapping.source_value:
            conflicts.append(f"mapping_source_mismatch:{mapping.source_path}")
            continue

        matching = [item for item in requests if item.get("component_type") == mapping.component_type]
        if len(matching) > 1:
            conflicts.append(f"ambiguous_catalog_target:{mapping.component_type}")
            continue
        if not matching:
            matching_item: dict[str, Any] = {
                "component_type": mapping.component_type,
                "requested_attributes": {},
            }
            requests.append(matching_item)
            matching = [matching_item]
        for item in matching:
            attributes = item.setdefault("requested_attributes", {})
            if not isinstance(attributes, dict):
                conflicts.append(f"malformed_catalog_request:{mapping.component_type}")
                continue
            old = attributes.get(mapping.catalog_field, mapping.catalog_value)
            if old != mapping.catalog_value:
                conflicts.append(f"catalog_choice_conflict:{mapping.component_type}.{mapping.catalog_field}")
            else:
                attributes[mapping.catalog_field] = mapping.catalog_value

    if conflicts:
        status = "conflict"
    elif unresolved:
        status = "clarification_required"
    else:
        status = "adapted"
    return AdaptationResult(
        status=status,
        catalog_requests=requests,
        unresolved_fields=sorted(set(unresolved)),
        conflicts=sorted(set(conflicts)),
    )


def evaluate_adaptation(case: ValidationCase, request: ValidationRequest) -> CheckResult:
    """Seal only a fully resolved deterministic adaptation outcome."""
    adapted = adapt_three_d_inputs(
        case.three_d_configuration,
        case.three_d_field_provenance,
        case.approved_adaptation_mappings,
        case.catalog_requests,
    )
    if adapted.status == "conflict":
        return CheckResult(
            check=CheckName.ADAPTATION,
            status=CheckStatus.FAILED,
            adaptation_result=adapted,
            message="Confirmed 3D choices conflict with approved adaptation or existing catalog inputs.",
            revision_feedback=RevisionFeedback(
                check=CheckName.ADAPTATION,
                explanation="Resolve the reported conflict while preserving explicitly confirmed choices.",
                affected_fields=adapted.conflicts[:30],
                customer_confirmation_required=True,
            ),
        )
    if adapted.status == "clarification_required":
        return CheckResult(
            check=CheckName.ADAPTATION,
            status=CheckStatus.CLARIFICATION_REQUIRED,
            adaptation_result=adapted,
            message="A 3D field lacks explicit confirmation or approved mapping.",
            clarification=ClarificationRequest(
                code="three_d_adaptation_confirmation_required",
                question="Please confirm the listed 3D choice or provide an approved mapping before validation continues.",
                affected_fields=adapted.unresolved_fields[:30],
            ),
        )
    if adapted.status != "adapted":
        return CheckResult(
            check=CheckName.ADAPTATION,
            status=CheckStatus.SKIPPED,
            adaptation_result=adapted,
            message="Required approved 3D-to-validation mappings are unavailable.",
        )
    evidence = EvidenceRecord(
        source=EvidenceSource.VALIDATION_ADAPTER,
        evidence_id="deterministic-adaptation",
        request_fingerprint=request.request_fingerprint,
        observed_at=datetime.now(timezone.utc),
        is_authoritative=True,
        is_current=True,
    )
    return _seal_check_result(CheckResult(
        check=CheckName.ADAPTATION,
        status=CheckStatus.PASSED,
        evidence=evidence,
        adaptation_result=adapted,
        message="Explicit confirmed 3D choices were adapted using the supplied approved mappings.",
    ))
