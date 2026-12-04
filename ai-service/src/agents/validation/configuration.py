"""Evaluate typed 3D compatibility/assembly evidence without copying 3D rules."""

from __future__ import annotations

from collections import Counter

from .contracts import ThreeDConfigurationEvidence, ThreeDConfigurationRequest
from .schemas import (
    CheckName,
    CheckResult,
    CheckStatus,
    ClarificationRequest,
    EvidenceSource,
    RevisionFeedback,
    ValidationRequest,
    _seal_check_result,
)


def evaluate_configuration_evidence(
    request: ThreeDConfigurationRequest,
    evidence: ThreeDConfigurationEvidence | None,
    decision_request: ValidationRequest,
) -> CheckResult:
    """Consume owner-provided compatibility and assembly facts only."""
    if evidence is None:
        return CheckResult(
            check=CheckName.COMPATIBILITY,
            status=CheckStatus.SKIPPED,
            message="3D compatibility and assembly evidence was not provided.",
        )
    if (
        evidence.source != EvidenceSource.THREE_D_AGENT
        or evidence.request_fingerprint != decision_request.request_fingerprint
        or evidence.configuration_fingerprint != request.configuration_fingerprint
        or not evidence.is_authoritative
        or not evidence.is_current
    ):
        return CheckResult(
            check=CheckName.COMPATIBILITY,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="3D evidence is stale, mismatched, or not authoritative for this configuration.",
        )
    if evidence.unresolved_mappings:
        return CheckResult(
            check=CheckName.COMPATIBILITY,
            status=CheckStatus.CLARIFICATION_REQUIRED,
            evidence=evidence,
            message="The 3D Agent reported unresolved design mappings.",
            clarification=ClarificationRequest(
                code="three_d_mapping_confirmation_required",
                question="Please confirm the unresolved design mapping before validation continues.",
                affected_fields=evidence.unresolved_mappings[:30],
                customer_confirmation_required=True,
            ),
        )
    if evidence.assembly_valid is None or not evidence.assembly_evidence_complete:
        return CheckResult(
            check=CheckName.COMPATIBILITY,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="The 3D evidence does not report an assembly validation outcome.",
        )
    expected: Counter[tuple[str, str]] = Counter()
    actual: Counter[tuple[str, str]] = Counter()
    for item in request.expected_assembly_components:
        expected[(item.component_type, item.component_id)] += item.quantity
    for item in evidence.assembly_components:
        actual[(item.component_type, str(item.component_id))] += item.quantity
    if evidence.assembly_valid and (not expected or actual != expected):
        return CheckResult(
            check=CheckName.COMPATIBILITY,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="Assembly evidence does not match the exact expected component IDs and quantities.",
        )

    if not evidence.compatible or not evidence.assembly_valid:
        message = "The 3D Agent reported an unsupported configuration or invalid assembly."
        feedback = RevisionFeedback(
            check=CheckName.COMPATIBILITY,
            explanation=message,
            affected_fields=evidence.unsupported_fields[:30] or ["three_d_configuration"],
            suggested_actions=["Revise only the unsupported fields reported by the 3D Configuration Agent."],
            customer_confirmation_required=False,
        )
        status = CheckStatus.FAILED
    else:
        message = "The 3D Configuration Agent confirmed compatibility and a validated assembly."
        feedback = None
        status = CheckStatus.PASSED
    return _seal_check_result(CheckResult(
        check=CheckName.COMPATIBILITY,
        status=status,
        evidence=evidence,
        message=message,
        revision_feedback=feedback,
    ))
