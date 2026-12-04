"""Package-local bridge from shared supervisor state to Validation Agent V2.

The caller must provide a ValidationCase assembled from trusted, confirmed
application inputs. This adapter never derives customer choices from prose or
AgentState and never selects evidence providers itself.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict

from ..shared.state import AgentState
from .agent import run_validation_agent
from .providers import DatabaseEvidenceProvider, PricingEvidenceProvider, ThreeDEvidenceProvider
from .decision import decide_validation
from .schemas import (
    CheckName, CheckResult, CheckStatus, DecisionRoute, FULL_DESIGN_REQUIRED_CHECKS,
    InventoryCheckInput, RequestedComponent, ValidationCase, ValidationDecision,
    ValidationMode, ValidationRequest,
)


_BRIEF_CATALOG_FIELDS = {
    # These are direct Brief-facet -> reviewed Database Agent column mappings.
    # Do not add transformations or synonyms here without an approved mapping.
    ("metal", "material"): "metal",
    ("stone", "stone"): "gem",
    ("stone_color", "stone"): "color",
    ("cut", "stone"): "cut",
    ("charm", "charm"): "design",
    ("charm_color", "charm"): "color",
}


def focused_catalog_case_from_brief(question: str, brief: Any) -> ValidationCase | None:
    """Build a catalog-only case from accepted Brief values stated this turn.

    Exact mention in the current customer message is required. The helper does
    not infer IDs, quantities, substitutions, style mappings, or stock claims.
    A focused case can never authorize complete design approval.
    """
    if not isinstance(question, str) or not isinstance(brief, dict):
        return None
    normalized_question = " ".join(question.split()).casefold()
    grouped: dict[str, dict[str, Any]] = {}
    for preference in brief.get("preferences", []):
        if not isinstance(preference, dict):
            continue
        field = preference.get("field")
        value = preference.get("value")
        intent = preference.get("intent")
        if (
            intent not in {"required", "preferred"}
            or not isinstance(value, str)
            or not value.strip()
            or " ".join(value.split()).casefold() not in normalized_question
        ):
            continue
        target = next((kind for (source, kind) in _BRIEF_CATALOG_FIELDS if source == field), None)
        if target is None:
            continue
        attribute = _BRIEF_CATALOG_FIELDS[(field, target)]
        attrs = grouped.setdefault(target, {})
        # Conflicting same-turn customer values remain unresolved. Never let a
        # later preference silently overwrite the first one.
        if attribute in attrs and attrs[attribute] != value:
            return None
        attrs[attribute] = value.strip()
    if not grouped:
        return None
    requests = [
        {"component_type": kind, "requested_attributes": attributes}
        for kind, attributes in sorted(grouped.items())
    ]
    return ValidationCase(mode=ValidationMode.FOCUSED, catalog_requests=requests)


def complete_case_from_requirements_brief(brief: Any) -> ValidationCase | None:
    """Build partial, fail-closed full-validation inputs from the server Brief.

    Only accepted required/preferred values map directly to reviewed database
    columns. Component IDs are intentionally unresolved until exact catalog
    evidence is returned. Other checks remain required and therefore cannot be
    approved by this partial handoff.
    """
    if not isinstance(brief, dict):
        return None
    grouped: dict[str, dict[str, Any]] = {}
    stone_count: int | None = None
    has_stone_preference = False
    for preference in brief.get("preferences", []):
        if not isinstance(preference, dict) or preference.get("intent") not in {"required", "preferred"}:
            continue
        field, value = preference.get("field"), preference.get("value")
        if field == "stone_count" and isinstance(value, str) and value.isdigit():
            stone_count = int(value)
        target = next((kind for source, kind in _BRIEF_CATALOG_FIELDS if source == field), None)
        if target is None or not isinstance(value, str) or not value.strip():
            continue
        attribute = _BRIEF_CATALOG_FIELDS[(field, target)]
        attributes = grouped.setdefault(target, {})
        if attribute in attributes and attributes[attribute] != value.strip():
            return None
        attributes[attribute] = value.strip()
        if target == "stone":
            has_stone_preference = True
    requests = [
        {"component_type": kind, "requested_attributes": attributes}
        for kind, attributes in sorted(grouped.items())
    ]
    components = []
    if has_stone_preference:
        components.append(RequestedComponent(
            component_type="stone", component_id=None,
            quantity=stone_count if stone_count is not None and stone_count > 0 else None,
        ))
    if not requests and not components:
        return None
    return ValidationCase(
        mode=ValidationMode.COMPLETE,
        catalog_requests=requests,
        inventory_request=InventoryCheckInput(components=components) if components else None,
    )


_INVENTORY_VALIDATION_INTENT = re.compile(
    r"\b(?:validate|check|verify|confirm)\b.{0,100}\b(?:inventory|stock|availability)\b|"
    r"\b(?:enough|sufficient)\s+(?:inventory|stock)\b|"
    r"\b(?:inventory|stock)\b.{0,80}\b(?:enough|sufficient|available)\b",
    re.IGNORECASE,
)
_STONE_SHAPES = ("round", "oval", "princess", "pear")


def _singularize_component_word(value: str) -> str:
    normalized = value.strip().casefold()
    if normalized.endswith("ies") and len(normalized) > 3:
        return normalized[:-3] + "y"
    if normalized.endswith("s") and not normalized.endswith("ss") and len(normalized) > 2:
        return normalized[:-1]
    return normalized


def focused_inventory_case_from_request(question: str, brief: Any = None) -> ValidationCase | None:
    """Build a focused catalog+inventory case only from explicit current text or the current confirmed Brief."""
    if not isinstance(question, str) or not _INVENTORY_VALIDATION_INTENT.search(question):
        return None

    shape_pattern = "|".join(re.escape(shape) for shape in _STONE_SHAPES)
    descriptor = re.search(
        rf"\b(?:(?:a|an|one|\d+)\s+)?(?P<shape>{shape_pattern})\s+"
        r"(?P<gem>[a-z][a-z-]*)(?:\s+(?:ring|stone|gem))?\b",
        question,
        re.IGNORECASE,
    )
    catalog_requests: list[dict[str, Any]] = []
    quantity: int | None = None
    gem: str | None = None
    if descriptor:
        gem = _singularize_component_word(descriptor.group("gem"))
        catalog_requests = [{
            "component_type": "stone",
            "requested_attributes": {
                "gem": gem,
                "cut": descriptor.group("shape").casefold(),
            },
        }]
        quantity_pattern = re.compile(
            rf"\b(?P<count>\d+|one|a|an)\s+(?:(?:{shape_pattern})\s+)?"
            r"(?P<gem>[a-z][a-z-]*)\b",
            re.IGNORECASE,
        )
        mentions = [
            (match.group("count").casefold(), _singularize_component_word(match.group("gem")))
            for match in quantity_pattern.finditer(question)
            if _singularize_component_word(match.group("gem")) == gem
        ]
        explicit = [count for count, _word in mentions if count not in {"a", "an"}]
        if explicit:
            parsed = []
            for count in explicit:
                if count.isdigit():
                    parsed.append(int(count))
                elif count == "one":
                    parsed.append(1)
            if parsed and len(set(parsed)) == 1:
                quantity = parsed[0]
            elif len(set(parsed)) > 1:
                quantity = None
        elif mentions:
            quantity = 1

    if not catalog_requests:
        # A saved Brief is server-owned within its conversation; do not use its
        # component preferences unless it describes one unambiguous stone.
        from_brief = complete_case_from_requirements_brief(brief)
        if from_brief is None:
            return None
        stone_requests = [item for item in from_brief.catalog_requests if item.get("component_type") == "stone"]
        stone_components = (
            [item for item in from_brief.inventory_request.components if item.component_type == "stone"]
            if from_brief.inventory_request else []
        )
        if len(stone_requests) != 1 or len(stone_components) != 1:
            return None
        catalog_requests = stone_requests
        quantity = stone_components[0].quantity

    if quantity is not None and quantity <= 0:
        return None
    return ValidationCase(
        mode=ValidationMode.FOCUSED,
        catalog_requests=catalog_requests,
        inventory_request=InventoryCheckInput(components=[
            RequestedComponent(component_type="stone", component_id=None, quantity=quantity),
        ]),
    )

def missing_input_check_results(message: str | None = None) -> list[CheckResult]:
    """Describe required checks that cannot start without server-owned inputs."""
    default_messages = {
        CheckName.CATALOG: "No typed confirmed catalog attributes or component IDs were handed off.",
        CheckName.INVENTORY: "Exact database component IDs and confirmed quantities are not available.",
        CheckName.COMPATIBILITY: "No canonical confirmed 3D configuration and exact expected assembly mapping are available.",
        CheckName.ADAPTATION: "No approved 3D-to-catalog mappings and field provenance are available.",
        CheckName.PRICE: "No approved price-preview currency/provider is available for the design.",
    }
    return [
        CheckResult(
            check=name,
            status=CheckStatus.SKIPPED,
            message=message or default_messages[name],
        )
        for name in FULL_DESIGN_REQUIRED_CHECKS
    ]


class SupervisorValidationOutput(BaseModel):
    """Decision plus an InterpretationResult-compatible payload for graph use.

    The current shared AgentState has no validation-decision channel. Callers
    can use ``result`` for its existing output channel and retain ``decision``
    at the node boundary; persisting the decision in graph state requires a
    separately approved shared-state field.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    decision: ValidationDecision
    result: dict[str, Any]


def _model_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        rendered = dump(mode="python")
        if isinstance(rendered, dict):
            return rendered
    return {}


def _graph_result(state: AgentState, decision: ValidationDecision) -> dict[str, Any]:
    """Keep the existing graph result shape and prevent unsupported approval claims."""
    existing = _model_mapping(state.result)
    prior_route = existing.get("route")
    existing["sources"] = existing.get("sources", [])
    existing["tool_calls"] = []

    if decision.approved:
        # Full approval may only decorate an existing structured design result.
        if prior_route == "configuration" and existing.get("design") is not None:
            existing.update(answer=decision.summary, clarification=None)
            return existing
        return {
            "route": "clarification",
            "clarification": "Validation completed, but no structured design result is available to return.",
            "missing_fields": ["structured_design_result"],
        }

    if decision.route == DecisionRoute.FOCUSED_CHECK_PASSED:
        if prior_route == "configuration" and existing.get("design") is not None:
            existing.update(answer=decision.summary, clarification=None)
            return existing
        return {"route": "clarification", "clarification": decision.summary}

    return {
        "route": "clarification",
        "clarification": decision.summary,
        "missing_fields": sorted({
            result.check.value
            for result in decision.check_results
            if result.status.value in {"skipped", "technical_error", "clarification_required"}
        }),
    }


def validate_supervisor_state(
    state: AgentState,
    *,
    model: Any,
    database_provider: DatabaseEvidenceProvider | None = None,
    pricing_provider: PricingEvidenceProvider | None = None,
    three_d_provider: ThreeDEvidenceProvider | None = None,
) -> SupervisorValidationOutput:
    """Invoke the shared Validation Agent using an explicitly trusted case.

    ``validation_case`` must be built by server-side application code from
    confirmed inputs, field provenance, and approved mappings. Passing an
    incomplete case is safe: deterministic policy withholds approval.
    """
    if not isinstance(state, AgentState):
        raise TypeError("state must be the shared AgentState")
    trusted = state.trusted_validation_inputs
    if trusted is None:
        case = ValidationCase(mode=ValidationMode.COMPLETE)
        request = ValidationRequest(
            request_fingerprint=case.request_fingerprint,
            mode=ValidationMode.COMPLETE,
            required_checks=list(FULL_DESIGN_REQUIRED_CHECKS),
            checks=missing_input_check_results(),
        )
        decision = decide_validation(request)
        return SupervisorValidationOutput(decision=decision, result=_graph_result(state, decision))

    validation_case = ValidationCase(
        mode=ValidationMode.COMPLETE,
        catalog_requests=trusted.catalog_requests,
        inventory_request=trusted.inventory_request,
        pricing_request=trusted.pricing_request,
        three_d_configuration=trusted.confirmed_configuration,
        three_d_field_provenance=trusted.field_provenance,
        approved_adaptation_mappings=trusted.approved_adaptation_mappings,
        expected_assembly_components=trusted.expected_assembly_components,
        revision_attempts=trusted.revision_attempts,
        max_revision_attempts=trusted.max_revision_attempts,
        previous_invalid_configuration=trusted.previous_invalid_configuration,
        previous_invalid_assembly_components=trusted.previous_invalid_assembly_components,
    )
    state_result = _model_mapping(state.result)
    state_design = _model_mapping(state_result.get("design"))
    price_design = (validation_case.pricing_request or {}).get("design")
    if (
        state_result.get("route") != "configuration"
        or not state_design
        or state_design != validation_case.three_d_configuration
        or not isinstance(price_design, dict)
        or price_design != validation_case.three_d_configuration
    ):
        request = ValidationRequest(
            request_fingerprint=validation_case.request_fingerprint,
            mode=ValidationMode.COMPLETE,
            required_checks=list(FULL_DESIGN_REQUIRED_CHECKS),
            checks=missing_input_check_results(
                "Trusted validation inputs do not match the current 3D configuration and design fingerprint."
            ),
            configuration_fingerprint=validation_case.configuration_fingerprint,
        )
        decision = decide_validation(request)
        return SupervisorValidationOutput(decision=decision, result=_graph_result(state, decision))
    if model is None:
        request = ValidationRequest(
            request_fingerprint=validation_case.request_fingerprint,
            mode=ValidationMode.COMPLETE,
            required_checks=list(FULL_DESIGN_REQUIRED_CHECKS),
            checks=[CheckResult(check=CheckName.CATALOG, status=CheckStatus.TECHNICAL_ERROR,
                                message="The shared validation model is unavailable.")],
            configuration_fingerprint=validation_case.configuration_fingerprint,
        )
        decision = decide_validation(request)
        return SupervisorValidationOutput(decision=decision, result=_graph_result(state, decision))

    output = run_validation_agent(
        state,
        validation_case,
        model=model,
        database_provider=database_provider,
        pricing_provider=pricing_provider,
        three_d_provider=three_d_provider,
    )
    if output.decision.approved:
        state_result = _model_mapping(state.result)
        state_design = _model_mapping(state_result.get("design"))
        pricing_request = validation_case.pricing_request or {}
        case_design = pricing_request.get("design")
        if (
            state_result.get("route") != "configuration"
            or not state_design
            or not isinstance(case_design, dict)
            or state_design != case_design
        ):
            raise ValueError(
                "An approval cannot be attached to graph state without the same structured design input."
            )
    return SupervisorValidationOutput(
        decision=output.decision,
        result=_graph_result(state, output.decision),
    )
