"""Deterministic exact catalog matching over Database Agent evidence."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from .contracts import CatalogCandidate, DatabaseCatalogRequest, DatabaseEvidence
from .schemas import (
    CatalogCandidateSummary,
    CatalogMatchResult,
    CheckName,
    CheckResult,
    CheckStatus,
    ClarificationRequest,
    EvidenceSource,
    RevisionFeedback,
    ValidationRequest,
    _seal_check_result,
)


ALLOWED_CATALOG_ATTRIBUTES = {
    "material": frozenset({"metal", "materialID"}),
    "stone": frozenset({
        "stoneID", "certificationID", "cut", "gem", "purity", "rarity",
        "color", "colorHex", "weight",
    }),
    "charm": frozenset({"charmID", "design", "color"}),
}
_ID_FIELDS = {"material": "materialID", "stone": "stoneID", "charm": "charmID"}
_NUMERIC_FIELDS = frozenset({"weight"})


def _same_value(left: Any, right: Any, *, numeric: bool = False) -> bool:
    if numeric:
        if isinstance(left, bool) or isinstance(right, bool):
            return False
        try:
            a, b = Decimal(str(left)), Decimal(str(right))
        except (InvalidOperation, TypeError, ValueError):
            return False
        return a.is_finite() and b.is_finite() and a == b
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    return " ".join(left.split()).casefold() == " ".join(right.split()).casefold()


def _exact(candidate: CatalogCandidate, component_type: str, requested: dict[str, Any], confirmed_id: str | None) -> bool:
    if candidate.component_type != component_type:
        return False
    if confirmed_id is not None and str(candidate.component_id) != confirmed_id:
        return False
    if not requested and confirmed_id is None:
        return False
    id_field = _ID_FIELDS[component_type]
    for field, value in requested.items():
        actual = str(candidate.component_id) if field == id_field else candidate.attributes.get(field)
        if not _same_value(actual, value, numeric=field in _NUMERIC_FIELDS):
            return False
    return True


def validate_catalog_evidence(
    request: DatabaseCatalogRequest,
    evidence: DatabaseEvidence | None,
    decision_request: ValidationRequest,
) -> CheckResult:
    """Match every requested component exactly; ambiguity is never auto-selected."""
    if evidence is None:
        return CheckResult(
            check=CheckName.CATALOG,
            status=CheckStatus.SKIPPED,
            message="Catalog evidence was not provided.",
        )
    if evidence.query_status == "failed":
        return CheckResult(
            check=CheckName.CATALOG,
            status=CheckStatus.TECHNICAL_ERROR,
            evidence=evidence,
            message="The Database Agent reported a catalog query failure.",
        )
    if (
        evidence.operation != "catalog"
        or
        evidence.source != EvidenceSource.DATABASE_AGENT
        or evidence.request_fingerprint != decision_request.request_fingerprint
        or not evidence.is_authoritative
        or not evidence.is_current
        or not evidence.result_complete
        or evidence.query_status != "succeeded"
        or evidence.truncated
    ):
        return CheckResult(
            check=CheckName.CATALOG,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="Catalog evidence is incomplete, stale, or not authoritative for this request.",
        )

    candidate_keys = [
        (candidate.component_type, str(candidate.component_id))
        for candidate in evidence.catalog_candidates
    ]
    if len(candidate_keys) != len(set(candidate_keys)):
        return CheckResult(
            check=CheckName.CATALOG,
            status=CheckStatus.SKIPPED,
            evidence=evidence,
            message="Catalog evidence contains duplicate component records.",
        )

    matches: list[CatalogMatchResult] = []
    invalid_request = False
    for item in request.items:
        allowed = ALLOWED_CATALOG_ATTRIBUTES[item.component_type]
        unknown = set(item.requested_attributes).difference(allowed)
        confirmed_id = item.confirmed_component_id
        if confirmed_id is not None:
            confirmed_id = confirmed_id.strip() or None
        if unknown or (not item.requested_attributes and confirmed_id is None):
            invalid_request = True
            matches.append(CatalogMatchResult(
                component_type=item.component_type,
                requested_attributes=item.requested_attributes,
                status="not_found",
            ))
            continue
        exact = [
            candidate for candidate in evidence.catalog_candidates
            if _exact(candidate, item.component_type, item.requested_attributes, confirmed_id)
        ]
        candidates = [
            CatalogCandidateSummary(
                component_id=str(candidate.component_id),
                component_type=candidate.component_type,
                attributes=candidate.attributes,
            )
            for candidate in exact
        ]
        if len(exact) == 1:
            matches.append(CatalogMatchResult(
                component_type=item.component_type,
                requested_attributes=item.requested_attributes,
                status="matched",
                selected_component_id=str(exact[0].component_id),
                candidates=candidates,
            ))
        elif len(exact) > 1:
            matches.append(CatalogMatchResult(
                component_type=item.component_type,
                requested_attributes=item.requested_attributes,
                status="ambiguous",
                candidates=candidates,
            ))
        else:
            matches.append(CatalogMatchResult(
                component_type=item.component_type,
                requested_attributes=item.requested_attributes,
                status="not_found",
            ))

    ambiguous = [match for match in matches if match.status == "ambiguous"]
    unavailable = [match for match in matches if match.status == "not_found"]
    if invalid_request:
        clarification = ClarificationRequest(
            code="catalog_choice_incomplete",
            question="Please add a distinguishing component detail so I can match the intended catalog option.",
            affected_fields=["catalog_preferences"],
            customer_confirmation_required=True,
        )
        status = CheckStatus.CLARIFICATION_REQUIRED
        message = "Catalog validation needs a complete, supported selection."
    elif ambiguous:
        questions = []
        affected_fields: list[str] = []
        preferred_fields = ("cut", "color", "weight", "purity", "rarity", "design", "metal")
        for match in ambiguous:
            candidates = match.candidates
            candidate_attributes = [candidate.attributes for candidate in candidates]
            varying_fields = [
                field for field in preferred_fields
                if len({str(attrs.get(field, "")).strip().casefold() for attrs in candidate_attributes
                        if attrs.get(field) not in (None, "")}) > 1
            ]
            varying_fields = [
                field for field in varying_fields
                if all(attrs.get(field) not in (None, "") for attrs in candidate_attributes)
            ]
            if varying_fields:
                affected_fields.extend(varying_fields)
                field_label = varying_fields[0].replace("_", " ")
                question = (
                    f"I found multiple matching options. Choose your preferred {field_label} below."
                )
            else:
                question = (
                    "I found multiple matching options, but the available details do not distinguish them. "
                    "What additional detail would you like to choose?"
                )
            questions.append(question)
        clarification = ClarificationRequest(
            code="ambiguous_catalog_match",
            question=" ".join(questions)[:1000],
            affected_fields=list(dict.fromkeys(affected_fields)) or ["catalog_preferences"],
            customer_confirmation_required=True,
        )
        status = CheckStatus.CLARIFICATION_REQUIRED
        message = "At least one catalog choice is ambiguous; no component was selected."
    elif unavailable:
        clarification = None
        status = CheckStatus.FAILED
        message = "One or more requested components have no exact catalog match."
    else:
        clarification = None
        status = CheckStatus.PASSED
        message = "Every requested catalog component has exactly one match."

    feedback = None
    if unavailable:
        feedback = RevisionFeedback(
            check=CheckName.CATALOG,
            explanation=message,
            affected_fields=["catalog_preferences"],
            suggested_actions=["Revise the requested catalog attributes or select an available component after customer confirmation."],
            customer_confirmation_required=True,
        )
    return _seal_check_result(CheckResult(
        check=CheckName.CATALOG,
        status=status,
        evidence=evidence,
        message=message,
        clarification=clarification,
        revision_feedback=feedback,
        catalog_matches=matches,
    ))
