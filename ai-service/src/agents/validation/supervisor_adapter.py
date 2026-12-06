"""Package-local bridge from shared supervisor state to Validation Agent V2.

The caller must provide a ValidationCase assembled from trusted, confirmed
application inputs. This adapter never derives customer choices from prose or
AgentState and never selects evidence providers itself.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from ..shared.state import AgentState
from .catalog import ALLOWED_CATALOG_ATTRIBUTES
from .agent import run_validation_agent
from .providers import DatabaseEvidenceProvider, PricingEvidenceProvider, ThreeDEvidenceProvider
from .decision import decide_validation
from .schemas import (
    CheckName, CheckResult, CheckStatus, DecisionRoute, FULL_DESIGN_REQUIRED_CHECKS,
    InventoryCheckInput, RequestedComponent, ValidationCase, ValidationDecision,
    ValidationMode, ValidationRequest,
)


_BRIEF_CATALOG_FIELDS = {
    ("metal", "material"): "metal",
    ("stone", "stone"): "gem",
    ("side_stone_1", "stone"): "gem",
    ("side_stone_2", "stone"): "gem",
    ("side_stone_3", "stone"): "gem",
    ("stone_color", "stone"): "color",
    ("color", "stone"): "color",
    ("cut", "stone"): "cut",
    ("charm", "charm"): "design",
    ("charm_color", "charm"): "color",
}


def _brief_catalog_target(field: str, value: str) -> tuple[str, str, dict[str, str]] | None:
    """Map builder display labels to the exact attributes used by its SQL catalog."""
    target = next((kind for source, kind in _BRIEF_CATALOG_FIELDS if source == field), None)
    if target is None:
        return None
    if field in {"stone", "side_stone_1", "side_stone_2", "side_stone_3"}:
        prefix = "Lab-grown "
        if value.strip().casefold().startswith(prefix.casefold()):
            return target, field, {"purity": "lab grown", "color": value.strip()[len(prefix):].strip()}
        return target, field, {"gem": value.strip(), "purity": "real gem"}
    attribute = _BRIEF_CATALOG_FIELDS[(field, target)]
    slot = "stone" if field in {"cut", "stone_color", "color"} else field
    return target, slot, {attribute: value.strip()}


def focused_catalog_case_from_brief(question: str, brief: Any) -> ValidationCase | None:
    """Build a catalog-only case from accepted Brief values stated this turn.

    Exact mention in the current customer message is required. The helper does
    not infer IDs, quantities, substitutions, style mappings, or stock claims.
    A focused case can never authorize complete design approval.
    """
    if not isinstance(question, str) or not isinstance(brief, dict):
        return None
    normalized_question = " ".join(question.split()).casefold()
    preferences = [
        preference for preference in brief.get("preferences", [])
        if isinstance(preference, dict)
        and preference.get("intent") in {"required", "preferred"}
        and isinstance(preference.get("value"), str)
    ]
    mentioned = [
        preference for preference in preferences
        if " ".join(preference["value"].split()).casefold() in normalized_question
    ]
    if not mentioned:
        return None
    relevant_fields = {item.get("field") for item in mentioned}
    # A cut or color choice must be checked against the already-confirmed center
    # stone. Reuse that saved value as context without treating it as a new choice.
    if relevant_fields.intersection({"stone", "cut", "stone_color", "color"}):
        relevant_fields.update({"stone", "cut", "stone_color", "color"})
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for preference in preferences:
        if not isinstance(preference, dict):
            continue
        field = preference.get("field")
        value = preference.get("value")
        if field not in relevant_fields or not isinstance(value, str) or not value.strip():
            continue
        mapped = _brief_catalog_target(field, value)
        if mapped is None:
            continue
        target, slot, attributes = mapped
        attrs = grouped.setdefault((target, slot), {})
        # Conflicting same-turn customer values remain unresolved. Never let a
        # later preference silently overwrite the first one.
        if any(key in attrs and attrs[key] != item for key, item in attributes.items()):
            return None
        attrs.update(attributes)
    if not grouped:
        return None
    requests = [
        {"component_type": kind, "requested_attributes": attributes}
        for (kind, _slot), attributes in sorted(grouped.items())
    ]
    return ValidationCase(mode=ValidationMode.FOCUSED, catalog_requests=requests)


def complete_case_from_requirements_brief(brief: Any, current_design: Any = None) -> ValidationCase | None:
    """Build partial, fail-closed full-validation inputs from the server Brief.

    Only accepted required/preferred values map directly to reviewed database
    columns. Component IDs are intentionally unresolved until exact catalog
    evidence is returned. Other checks remain required and therefore cannot be
    approved by this partial handoff.
    """
    if not isinstance(brief, dict):
        return None
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    stone_quantities: dict[str, tuple[str, int]] = {}
    budget: tuple[float, str] | None = None
    for preference in brief.get("preferences", []):
        if not isinstance(preference, dict) or preference.get("intent") not in {"required", "preferred"}:
            continue
        field, value = preference.get("field"), preference.get("value")
        if (
            field == "budget_max" and isinstance(preference.get("amount"), (int, float))
            and not isinstance(preference.get("amount"), bool)
            and preference["amount"] > 0 and isinstance(preference.get("unit"), str)
            and preference["unit"].strip()
        ):
            budget = (float(preference["amount"]), preference["unit"].strip().upper())
        if not isinstance(value, str) or not value.strip():
            continue
        mapped = _brief_catalog_target(field, value)
        if mapped is None:
            continue
        target, slot, requested = mapped
        attributes = grouped.setdefault((target, slot), {})
        if any(key in attributes and attributes[key] != item for key, item in requested.items()):
            return None
        attributes.update(requested)
        if target == "stone" and field in {"stone", "side_stone_1", "side_stone_2", "side_stone_3"}:
            key = value.strip().casefold()
            label, quantity = stone_quantities.get(key, (value.strip(), 0))
            stone_quantities[key] = (label, quantity + 1)
    requests = [
        {"component_type": kind, "requested_attributes": attributes}
        for (kind, _slot), attributes in sorted(grouped.items())
    ]
    components = []
    design = current_design if isinstance(current_design, dict) and current_design else None
    if design and design.get("style") == "tennis" and stone_quantities:
        physical_count = design.get("stone_count") or design.get("count")
        label_key = next(iter(stone_quantities))
        label, _ = stone_quantities[label_key]
        if isinstance(physical_count, int) and physical_count > 0:
            stone_quantities[label_key] = (label, physical_count)
    if stone_quantities:
        components.extend(
            RequestedComponent(component_type="stone", component_id=None, quantity=quantity)
            for _label, quantity in stone_quantities.values()
        )
    pricing_request = None
    if design is not None and budget is not None:
        pricing_request = {
            "design": dict(design),
            "budget": budget[0],
            "budget_currency": budget[1],
        }
    if not requests and not components and pricing_request is None:
        return None
    return ValidationCase(
        mode=ValidationMode.COMPLETE,
        catalog_requests=requests,
        inventory_request=(
            InventoryCheckInput(
                components=components,
                material_id=None,
            )
            if components or any(kind == "material" for kind, _slot in grouped) else None
        ),
        pricing_request=pricing_request,
    )


_INVENTORY_VALIDATION_INTENT = re.compile(
    r"\b(?:validate|check|verify|confirm)\b.{0,100}\b(?:inventory|stock|availability)\b|"
    r"\b(?:enough|sufficient)\s+(?:inventory|stock)\b|"
    r"\b(?:inventory|stock)\b.{0,80}\b(?:enough|sufficient|available)\b",
    re.IGNORECASE,
)
_STONE_SHAPES = ("round", "oval", "princess", "pear")
_QUANTITY_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20,
}
_CATALOG_COMPONENT_ATTRIBUTES = ALLOWED_CATALOG_ATTRIBUTES


class InterpretedInventoryComponent(BaseModel):
    """Untrusted language interpretation; every value is checked against the turn."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    component_type: str
    requested_attributes: dict[str, str] = Field(min_length=1, max_length=8)
    quantity: StrictInt | None = Field(default=None, ge=1)
    quantity_evidence: str | None = Field(default=None, min_length=1, max_length=160)


class InterpretedInventoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    components: list[InterpretedInventoryComponent] = Field(min_length=1, max_length=10)


def focused_inventory_case_from_interpretation(
    question: str, interpretation: Any, brief: Any = None,
) -> ValidationCase | None:
    """Constrain supervisor interpretation to literal, confirmed typed inputs.

    The model identifies field roles only. It cannot introduce synonyms,
    component values, or quantities: each value must occur in the current turn
    or the server-owned confirmed brief, then catalog evidence must match it.
    """
    if not isinstance(question, str):
        return None
    if hasattr(interpretation, "model_dump"):
        interpretation = interpretation.model_dump()
    try:
        parsed = InterpretedInventoryRequest.model_validate(interpretation)
    except (TypeError, ValueError):
        return None
    text = " ".join(question.split()).casefold()
    confirmed_values = {
        " ".join(str(item.get("value", "")).split()).casefold()
        for item in (brief.get("preferences", []) if isinstance(brief, dict) else [])
        if isinstance(item, dict) and item.get("intent") in {"required", "preferred"}
    }
    brief_counts = set()
    if isinstance(brief, dict):
        brief_counts.update(
            str(item.get("value")) for item in brief.get("preferences", [])
            if isinstance(item, dict) and item.get("field") == "stone_count"
            and item.get("intent") in {"required", "preferred"}
            and isinstance(item.get("value"), str) and item["value"].isdigit()
        )
    allowed = {
        "stone": _CATALOG_COMPONENT_ATTRIBUTES["stone"] - {"stoneID", "certificationID"},
        "charm": _CATALOG_COMPONENT_ATTRIBUTES["charm"] - {"charmID"},
    }
    catalog_requests: list[dict[str, Any]] = []
    inventory_components: list[RequestedComponent] = []
    seen: set[tuple[str, tuple[tuple[str, str], ...]]] = set()
    for item in parsed.components:
        if item.component_type not in allowed:
            return None
        attrs = {key: value.strip() for key, value in item.requested_attributes.items()}
        if not attrs or set(attrs).difference(allowed[item.component_type]):
            return None
        for value in attrs.values():
            normalized = " ".join(value.split()).casefold()
            if normalized not in text and normalized not in confirmed_values:
                return None
        if item.quantity is not None:
            quantity_is_confirmed_in_brief = (
                str(item.quantity) in brief_counts
                and all(" ".join(value.split()).casefold() in confirmed_values for value in attrs.values())
            )
            quote = " ".join((item.quantity_evidence or "").split()).casefold()
            if quote and quote in text and any(
                " ".join(value.split()).casefold() in quote for value in attrs.values()
            ):
                quantity_matches = list(re.finditer(
                    r"\b(?P<count>\d+|" + "|".join(_QUANTITY_WORDS) + r"|a|an|single)\b",
                    quote,
                ))
                quantity_match = quantity_matches[0] if len(quantity_matches) == 1 else None
                if quantity_match and re.match(
                    r"\s*(?:mm|millimeters?|cm|centimeters?|inches?|diameter|size)\b",
                    quote[quantity_match.end():],
                ):
                    quantity_match = None
                count_word = quantity_match.group("count") if quantity_match else None
                stated_quantity = (
                    int(count_word) if count_word and count_word.isdigit()
                    else _QUANTITY_WORDS.get(count_word, 1 if count_word in {"a", "an", "single"} else None)
                )
                quantity_is_confirmed_in_turn = stated_quantity == item.quantity
            else:
                quantity_is_confirmed_in_turn = False
            if not quantity_is_confirmed_in_turn and not quantity_is_confirmed_in_brief:
                return None
        key = (item.component_type, tuple(sorted((k, v.casefold()) for k, v in attrs.items())))
        if key in seen:
            return None
        seen.add(key)
        catalog_requests.append({"component_type": item.component_type, "requested_attributes": attrs})
        inventory_components.append(RequestedComponent(
            component_type=item.component_type, component_id=None, quantity=item.quantity,
        ))
    return ValidationCase(
        mode=ValidationMode.FOCUSED,
        catalog_requests=catalog_requests,
        inventory_request=InventoryCheckInput(components=inventory_components),
    )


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

    # Keep a small, deterministic fast path for established wording. Other
    # natural-language forms are interpreted by the supervisor into the same
    # constrained request contract and still require exact catalog evidence.
    shape_pattern = "|".join(re.escape(shape) for shape in _STONE_SHAPES)
    descriptors = list(re.finditer(
        rf"\b(?:(?:a|an|one|\d+)\s+)?(?P<shape>{shape_pattern})\s+"
        r"(?P<gem>[a-z][a-z-]*)(?:\s+(?:ring|stone|gem))?\b",
        question,
        re.IGNORECASE,
    ))
    # The small fast path is intentionally single-component. Multiple
    # descriptors go through the structured interpreter or clarification.
    if len(descriptors) > 1:
        return None
    descriptor = descriptors[0] if descriptors else None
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
            rf"\b(?P<count>\d+|{'|'.join(_QUANTITY_WORDS)}|a|an)\s+(?:(?:{shape_pattern})\s+)?"
            r"(?P<gem>[a-z][a-z-]*)\b", re.IGNORECASE,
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
                elif count in _QUANTITY_WORDS:
                    parsed.append(_QUANTITY_WORDS[count])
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

    Graph callers store the decision in AgentState.validation_decision and use
    ``result`` for the existing customer-facing result channel.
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
        return {"route": "clarification", "clarification": "The requested validation check is complete."}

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
