"""Deterministic routing from typed validation evidence.

Adapted from the previous Validation Agent's decision module: technical errors
precede design outcomes; approval requires complete passed checks; ambiguity
requires customer clarification; unchanged repeated revisions and retry limits
stop automatic revision. This module evaluates supplied results only.
"""

from __future__ import annotations

from .schemas import (
    CheckResult,
    CheckStatus,
    DecisionRoute,
    EvidenceSource,
    FULL_DESIGN_REQUIRED_CHECKS,
    RevisionFeedback,
    ValidationMode,
    ValidationDecision,
    ValidationRequest,
)


def _evidence_is_usable(check: CheckResult, request: ValidationRequest) -> bool:
    evidence = check.evidence
    expected_source = {
        "catalog": EvidenceSource.DATABASE_AGENT,
        "inventory": EvidenceSource.DATABASE_AGENT,
        "compatibility": EvidenceSource.THREE_D_AGENT,
        "adaptation": EvidenceSource.VALIDATION_ADAPTER,
        "price": EvidenceSource.PRICING_SERVICE,
    }.get(check.check.value)
    return bool(
        evidence
        and expected_source is not None
        and evidence.source == expected_source
        and evidence.is_authoritative
        and evidence.is_current
        and evidence.request_fingerprint == request.request_fingerprint
        and check._is_validated()
    )


def decide_validation(request: ValidationRequest) -> ValidationDecision:
    """Choose a safe route; never performs or infers an external check."""
    by_name = {result.check: result for result in request.checks}
    # Duplicate results make the evidence set ambiguous, so it cannot approve.
    duplicate_names = len(by_name) != len(request.checks)
    unexpected_names = set(by_name).difference(request.required_checks)
    invalid_full_plan = (
        request.mode == ValidationMode.COMPLETE
        and set(request.required_checks) != set(FULL_DESIGN_REQUIRED_CHECKS)
    )
    required = [by_name.get(name) for name in request.required_checks]
    results = list(request.checks)
    technical = any(result is not None and result.status == CheckStatus.TECHNICAL_ERROR for result in required)
    missing_or_unusable = duplicate_names or bool(unexpected_names) or invalid_full_plan or not required or any(
        result is None
        or result.status == CheckStatus.SKIPPED
        or (result.status in {CheckStatus.PASSED, CheckStatus.FAILED} and not _evidence_is_usable(result, request))
        or (result.status == CheckStatus.CLARIFICATION_REQUIRED and result.evidence is not None
            and not _evidence_is_usable(result, request))
        for result in required
    )
    complete = not missing_or_unusable and not technical
    clarifications = [
        result.clarification
        for result in required
        if result is not None
        and result.status == CheckStatus.CLARIFICATION_REQUIRED
        and result.clarification is not None
    ]
    feedback = [
        result.revision_feedback
        for result in required
        if result is not None
        and result.status == CheckStatus.FAILED
        and result.revision_feedback is not None
    ]
    repeated = bool(
        request.configuration_fingerprint
        and request.last_revision_configuration_fingerprint
        and request.configuration_fingerprint == request.last_revision_configuration_fingerprint
    )

    def check_details(predicate) -> list[str]:
        details: list[str] = []
        for name, result in zip(request.required_checks, required):
            if predicate(name, result):
                detail = result.message if result is not None else "No result was produced."
                details.append(f"{name.value}: {detail or 'Required evidence is unavailable.'}")
        return details

    technical_details = check_details(
        lambda _name, result: result is not None and result.status == CheckStatus.TECHNICAL_ERROR
    )
    clarification_details = check_details(
        lambda _name, result: result is not None and result.status in {
            CheckStatus.CLARIFICATION_REQUIRED, CheckStatus.SKIPPED,
        }
    )
    incomplete_details = check_details(
        lambda name, result: (
            result is None
            or result.status == CheckStatus.SKIPPED
            or result.status in {CheckStatus.PASSED, CheckStatus.FAILED} and not _evidence_is_usable(result, request)
            or result.status == CheckStatus.CLARIFICATION_REQUIRED and result.evidence is not None
            and not _evidence_is_usable(result, request)
            or invalid_full_plan and name in FULL_DESIGN_REQUIRED_CHECKS
        )
    )
    detail_text = lambda items: "; ".join(items)[:800]

    if technical:
        route = DecisionRoute.TECHNICAL_ERROR
        summary = "Validation could not complete: " + detail_text(technical_details) + ". Approval is withheld. Retry after the named service is available."
        complete = False
    elif clarifications or any(
        result is not None and result.status == CheckStatus.CLARIFICATION_REQUIRED
        for result in required
    ):
        route = DecisionRoute.CLARIFICATION_REQUIRED
        summary = "Clarification is required before validation can continue: " + detail_text(clarification_details) + ". Approval is withheld."
        complete = False
    elif missing_or_unusable:
        route = DecisionRoute.INCOMPLETE_VALIDATION
        summary = "Validation is incomplete: " + detail_text(incomplete_details) + ". Approval is withheld."
        complete = False
    elif (
        request.mode == ValidationMode.FOCUSED
        and required
        and all(result is not None and result.status == CheckStatus.PASSED for result in required)
    ):
        route = DecisionRoute.FOCUSED_CHECK_PASSED
        summary = "The requested focused check passed; full design validation has not been completed."
        complete = False
    elif (
        request.mode == ValidationMode.COMPLETE
        and set(request.required_checks) == set(FULL_DESIGN_REQUIRED_CHECKS)
        and required
        and all(result is not None and result.status == CheckStatus.PASSED for result in required)
    ):
        route = DecisionRoute.APPROVED
        summary = "Every required validation check has current authoritative evidence and passed."
    elif repeated or request.revision_attempts >= request.max_revision_attempts:
        route = DecisionRoute.RETRY_LIMIT_REACHED
        summary = "The design reached the revision limit or repeated unchanged; stop automatic revisions and request human review."
    else:
        route = DecisionRoute.REVISION_REQUIRED
        summary = "Complete authoritative checks found a design issue that needs a constrained revision."

    next_attempts = request.revision_attempts + 1 if route == DecisionRoute.REVISION_REQUIRED else request.revision_attempts
    next_fingerprint = (
        request.configuration_fingerprint
        if route in {DecisionRoute.REVISION_REQUIRED, DecisionRoute.RETRY_LIMIT_REACHED}
        else request.last_revision_configuration_fingerprint
    )
    return ValidationDecision(
        route=route,
        approved=route == DecisionRoute.APPROVED,
        complete_validation=complete,
        request_fingerprint=request.request_fingerprint,
        summary=summary,
        check_results=results,
        clarifications=clarifications,
        revision_feedback=feedback,
        revision_attempts=next_attempts,
        max_revision_attempts=request.max_revision_attempts,
        repeated_unchanged_configuration=repeated,
        last_invalid_configuration_fingerprint=next_fingerprint,
    )
