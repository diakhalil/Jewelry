"""Budget comparison using an injected authoritative backend pricing provider."""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation

from .contracts import PricingEvidence, PricingRequest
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


def validate_price_evidence(
    request: PricingRequest,
    evidence: PricingEvidence | None,
    decision_request: ValidationRequest,
) -> CheckResult:
    """Compare a backend quote to a budget only when both currencies are explicit."""
    if evidence is None:
        return CheckResult(
            check=CheckName.PRICE,
            status=CheckStatus.SKIPPED,
            message="Authoritative pricing evidence was not provided.",
        )
    if (
        evidence.source != EvidenceSource.PRICING_SERVICE
        or evidence.request_fingerprint != decision_request.request_fingerprint
        or evidence.design_fingerprint != request.design_fingerprint
        or not evidence.is_authoritative
        or not evidence.is_current
        or not math.isfinite(evidence.computed_total)
    ):
        return CheckResult(
            check=CheckName.PRICE,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="Pricing evidence is stale, mismatched, or not authoritative for this request.",
        )
    if request.budget is None:
        return CheckResult(
            check=CheckName.PRICE,
            status=CheckStatus.CLARIFICATION_REQUIRED,
            evidence=evidence,
            computed_total=evidence.computed_total,
            currency=evidence.currency,
            message="A budget is required for budget validation.",
            clarification=ClarificationRequest(
                code="budget_required",
                question="What budget should I use for this design? Please include its currency.",
                affected_fields=["budget", "budget_currency"],
                customer_confirmation_required=True,
            ),
        )
    if not evidence.currency or not request.budget_currency:
        return CheckResult(
            check=CheckName.PRICE,
            status=CheckStatus.CLARIFICATION_REQUIRED,
            evidence=evidence,
            computed_total=evidence.computed_total,
            currency=evidence.currency,
            message="The price and budget currencies must both be explicit before they can be compared.",
            clarification=ClarificationRequest(
                code="budget_currency_required",
                question="Please confirm the currency for both the quoted price and your budget.",
                affected_fields=["price_currency", "budget_currency"],
                customer_confirmation_required=True,
            ),
        )
    price_currency = evidence.currency.strip().upper()
    budget_currency = request.budget_currency.strip().upper()
    if not price_currency or price_currency != budget_currency:
        return CheckResult(
            check=CheckName.PRICE,
            status=CheckStatus.CLARIFICATION_REQUIRED,
            evidence=evidence,
            computed_total=evidence.computed_total,
            currency=evidence.currency,
            message="The quoted price and budget use different currencies; no conversion was applied.",
            clarification=ClarificationRequest(
                code="budget_currency_mismatch",
                question="Please provide a budget in the quoted price currency or confirm an approved conversion policy.",
                affected_fields=["price_currency", "budget_currency"],
                customer_confirmation_required=True,
            ),
        )
    if evidence.budget is not None and evidence.budget != request.budget:
        return CheckResult(
            check=CheckName.PRICE,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="The pricing evidence was generated for a different budget.",
        )
    if evidence.budget_currency and evidence.budget_currency.strip().upper() != budget_currency:
        return CheckResult(
            check=CheckName.PRICE,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="The pricing evidence budget currency does not match the current request.",
        )

    try:
        within_budget = Decimal(str(evidence.computed_total)) <= Decimal(str(request.budget))
    except (InvalidOperation, TypeError, ValueError):
        return CheckResult(
            check=CheckName.PRICE,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="The quoted total or budget cannot be compared safely.",
        )
    if within_budget:
        status = CheckStatus.PASSED
        message = "The authoritative design total is within the stated budget."
        feedback = None
    else:
        status = CheckStatus.FAILED
        message = "The authoritative design total exceeds the stated budget."
        feedback = RevisionFeedback(
            check=CheckName.PRICE,
            explanation=message,
            affected_fields=["design", "budget"],
            suggested_actions=["Revise the design within the stated budget or ask the customer before changing the budget."],
            customer_confirmation_required=False,
        )
    return _seal_check_result(CheckResult(
        check=CheckName.PRICE,
        status=status,
        evidence=evidence,
        computed_total=evidence.computed_total,
        currency=evidence.currency,
        message=message,
        revision_feedback=feedback,
    ))
