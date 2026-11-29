"""Deterministically adapt a Requirements Agent Brief to validation inputs.

This module only prepares focused catalog queries. A Brief is not a canonical
design, does not contain database component IDs or inventory quantities, and
cannot establish complete validation or approval.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from src.agents.brief import Brief, Preference
from .agent import ValidationAgentRequest


class BriefAdapterResult(BaseModel):
    """Prepared validation request plus explicit mapping/readiness metadata."""

    status: Literal["focused_catalog_only", "clarification_required"]
    request: ValidationAgentRequest
    catalog_preferences: dict[str, Any] | None = None
    preference_provenance: list[dict[str, Any]] = Field(default_factory=list)
    clarifications: list[dict[str, Any]] = Field(default_factory=list)
    ready_for_focused_catalog_check: bool = False
    ready_for_complete_validation: Literal[False] = False
    complete_validation_note: str = (
        "A Requirements Agent Brief alone cannot establish complete validation or approval."
    )


_ACTIVE_INTENTS = {"required", "preferred"}
_SCALAR_FIELDS = {
    "jewelry_type", "style", "metal", "measurement", "budget_max", "budget_min",
    "stone", "stone_count", "side_stone_1", "side_stone_2", "cut", "stone_color",
    "birth_month", "chain", "personalization", "lettering_style", "charm",
    "charm_color", "charm_text", "earring_shape", "backing",
}
_STONE_FIELDS = ("stone", "side_stone_1", "side_stone_2")


def _clarification(code: str, message: str, fields: list[str]) -> dict[str, Any]:
    return {"code": code, "message": message, "fields": fields, "blocking": True}


def _active_choices(brief: Brief, field: str) -> list[Preference]:
    return [
        preference for preference in brief.preferences
        if preference.field == field and preference.intent in _ACTIVE_INTENTS
    ]


def _distinct(choices: list[Preference]) -> list[Preference]:
    values: set[str] = set()
    result = []
    for choice in choices:
        normalized = " ".join(choice.value.split()).casefold()
        if normalized not in values:
            values.add(normalized)
            result.append(choice)
    return result


def _provenance(brief: Brief) -> list[dict[str, Any]]:
    return [
        {
            "source": f"requirements_brief.preferences[{index}]",
            "field": preference.field,
            "value": preference.value,
            "intent": preference.intent,
            "explicitly_stated": preference.intent in _ACTIVE_INTENTS,
            "delegation_quote": preference.delegation_quote,
            "amount": preference.amount,
            "unit": preference.unit,
        }
        for index, preference in enumerate(brief.preferences)
    ]


def adapt_brief_to_validation_request(
    brief: Brief | Mapping[str, Any],
    conversation_id: Any,
    *,
    message: str | None = None,
) -> BriefAdapterResult:
    """Build a session-scoped ValidationAgentRequest without inventing fields.

    The only generated validator input is ``catalog_preferences`` using the
    exact catalog.py contracts. Inventory, price, proposed-design and 3D inputs
    stay unset because Brief does not establish their required canonical data.
    """

    clarifications: list[dict[str, Any]] = []
    try:
        if isinstance(brief, Brief):
            parsed = brief
        elif callable(getattr(brief, "model_dump", None)):
            # The supervisor is imported as ``agents`` while the validator is
            # imported as ``src.validation`` in the current app. Pydantic
            # models may therefore have equivalent data but different Python
            # class identities; serialize through the declared Brief schema.
            parsed = Brief.model_validate(brief.model_dump(mode="python"))
        else:
            parsed = Brief.model_validate(brief)
    except (ValidationError, TypeError, ValueError):
        parsed = Brief()
        clarifications.append(_clarification(
            "invalid_requirements_brief",
            "The Requirements Agent Brief does not match its declared schema; confirm the brief before validation.",
            ["brief"],
        ))

    # Preserve the full original Brief data and intent/provenance for the
    # Validation Agent. Do not transform delegated or excluded choices into
    # concrete validation inputs.
    provenance = _provenance(parsed)
    customer_preferences = {
        "requirements_brief": parsed.model_dump(mode="json"),
        "preference_provenance": provenance,
        "conversation_id": str(conversation_id),
        "validation_scope": "focused_catalog_only",
    }

    for conflict in parsed.conflicts:
        clarifications.append(_clarification(
            "brief_conflict",
            f"Resolve this Requirements Agent conflict before validation: {conflict}",
            ["brief.conflicts"],
        ))
    for missing in parsed.missing:
        clarifications.append(_clarification(
            "brief_field_missing",
            f"The Requirements Agent Brief is missing {missing.replace('_', ' ')}.",
            [f"brief.{missing}"],
        ))

    for field in _SCALAR_FIELDS:
        choices = _distinct(_active_choices(parsed, field))
        if len(choices) > 1:
            clarifications.append(_clarification(
                "conflicting_brief_preferences",
                f"The Brief contains multiple active values for {field.replace('_', ' ')}; ask the customer which value to use.",
                [f"brief.{field}"],
            ))

    preferences: dict[str, Any] = {}

    metal_choices = _distinct(_active_choices(parsed, "metal"))
    if len(metal_choices) == 1:
        # The catalog matcher accepts the database's literal metal label.
        preferences["material"] = metal_choices[0].value

    stone_queries: list[dict[str, str]] = []
    stone_fields_with_choices = [
        (field, _distinct(_active_choices(parsed, field))) for field in _STONE_FIELDS
    ]
    selected_stones = [(field, choices[0]) for field, choices in stone_fields_with_choices if len(choices) == 1]
    has_birthstone_context = (
        any(choice.value.strip().casefold() == "birthstone" for choice in _active_choices(parsed, "style"))
        or bool(_active_choices(parsed, "birth_month"))
    )
    if has_birthstone_context:
        clarifications.append(_clarification(
            "birth_month_catalog_mapping_unavailable",
            "The catalog matcher has no birth-month field or verified month-to-gem mapping. Keep the month preference and ask the catalog/design owners for an approved mapping.",
            ["brief.birth_month", "catalog_preferences.stones"],
        ))

    for field, choice in selected_stones:
        value = " ".join(choice.value.split())
        lab_match = re.fullmatch(r"lab-grown\s+(.+)", value, flags=re.IGNORECASE)
        if lab_match:
            # These are literal supported catalog fields. No gem species is
            # inferred from the phrase, so returned candidates may be ambiguous.
            query = {"purity": "lab grown", "color": lab_match.group(1)}
            clarifications.append(_clarification(
                "gemstone_identity_ambiguous",
                "The Brief specifies a lab-grown color but no gemstone species. Catalog candidates must be shown for customer confirmation; no species will be selected automatically.",
                [f"brief.{field}", "catalog_preferences.stones"],
            ))
        elif has_birthstone_context:
            # A month/color/cut combination is not converted to a gemstone
            # identity because the accepted catalog API has no month attribute.
            continue
        else:
            query = {"gem": value}

        colors = _distinct(_active_choices(parsed, "stone_color"))
        cuts = _distinct(_active_choices(parsed, "cut"))
        if colors:
            if len(selected_stones) == 1:
                query["color"] = colors[0].value
            else:
                clarifications.append(_clarification(
                    "stone_color_scope_ambiguous",
                    "The Brief has one stone color for multiple stone positions; confirm which component(s) it describes.",
                    ["brief.stone_color", "brief.stone", "brief.side_stone_1", "brief.side_stone_2"],
                ))
        # Requirements currently records cut as the center-stone cut. It is
        # only attached to the center (stone) position; never copy it to sides.
        if cuts and field == "stone":
            query["cut"] = cuts[0].value
        stone_queries.append(query)

    unscoped_cut = _active_choices(parsed, "cut") and not _active_choices(parsed, "stone")
    if unscoped_cut:
        clarifications.append(_clarification(
            "stone_cut_target_missing",
            "The Brief specifies a cut but no center stone to which the current Requirements contract assigns it.",
            ["brief.cut", "brief.stone"],
        ))
    if stone_queries:
        preferences["stones"] = stone_queries

    charm_choices = _distinct(_active_choices(parsed, "charm"))
    charm_color_choices = _distinct(_active_choices(parsed, "charm_color"))
    if len(charm_choices) == 1 or len(charm_color_choices) == 1:
        charm_query: dict[str, str] = {}
        if len(charm_choices) == 1:
            # The catalog contract exposes charm design and color. This is an
            # exact lookup term, not a style or generator mapping.
            charm_query["design"] = charm_choices[0].value
        if len(charm_color_choices) == 1:
            charm_query["color"] = charm_color_choices[0].value
        preferences["charms"] = [charm_query]

    if _active_choices(parsed, "earring_shape"):
        clarifications.append(_clarification(
            "earring_shape_catalog_mapping_unavailable",
            "The catalog contract has charm design and color fields but no agreed mapping from earring_shape to a database design value.",
            ["brief.earring_shape", "catalog_preferences.charms"],
        ))

    active_styles = _distinct(_active_choices(parsed, "style"))
    if active_styles:
        clarifications.append(_clarification(
            "jewelry_style_mapping_unavailable",
            "Requirements Agent styles are not mapped to the Validation Agent's price-product or 3D-generator styles. The style is preserved, but no design or 3D configuration is generated.",
            ["brief.style", "price_request.design.product.style", "three_d_configuration.style"],
        ))

    measurements = _active_choices(parsed, "measurement")
    if measurements:
        jewelry_type = parsed.jewelry_type
        if jewelry_type == "ring":
            message = (
                "The Brief measurement is not converted to a 3D ring size. A US ring size and an inner diameter are distinct, and no approved conversion is part of the validation contract."
            )
        elif jewelry_type == "bracelet":
            message = (
                "The Brief bracelet length is not converted to the 3D generator's bracelet diameter; those are different measurements."
            )
        else:
            message = (
                "The current 3D validation contract has no agreed mapping for this jewelry measurement."
            )
        clarifications.append(_clarification(
            "measurement_mapping_unavailable", message,
            ["brief.measurement", "three_d_configuration"],
        ))

    budgets = _distinct(_active_choices(parsed, "budget_max"))
    if budgets:
        budget = budgets[0]
        clarifications.append(_clarification(
            "budget_currency_compatibility_unestablished",
            "The Brief budget and its currency are preserved, but the authoritative backend price response has no established currency contract. Numeric budget comparison is disabled until both currencies are confirmed compatible.",
            ["brief.budget_max", "price_request.budget", "backend_price_currency"],
        ))

    if selected_stones or charm_choices or charm_color_choices:
        # Brief has no component-ID or inventory-quantity property. A visual
        # ring stone_count is intentionally not copied into catalog quantities.
        clarifications.append(_clarification(
            "confirmed_component_ids_and_quantities_required",
            "The Brief does not carry confirmed database component IDs or inventory quantities. Preserve any stone_count as a design preference, but obtain explicit component IDs and quantities before inventory or price validation.",
            ["brief.stone_count", "brief.stone", "brief.charm", "three_d_confirmed_components", "inventory_request"],
        ))

    if not preferences:
        clarifications.append(_clarification(
            "no_supported_catalog_query",
            "No explicit Brief preference could be safely mapped to the current material, stone, or charm catalog query contract.",
            ["brief.preferences", "catalog_preferences"],
        ))

    request = ValidationAgentRequest(
        session_id=str(conversation_id),
        customer_preferences=customer_preferences,
        # Explicitly clear every request-scoped validation input. The
        # Validation Agent shares a MemorySaver per session, so omitted keys
        # must not inherit an earlier turn's design or evidence inputs.
        proposed_design=None,
        budget=None,
        inventory_request={},
        price_request=None,
        catalog_preferences=preferences or None,
        three_d_configuration=None,
        three_d_field_provenance=None,
        three_d_confirmed_components=None,
        three_d_approved_mappings=None,
        revision_state=None,
        message=message,
    )
    can_query_catalog = bool(preferences)
    return BriefAdapterResult(
        status="focused_catalog_only" if can_query_catalog else "clarification_required",
        request=request,
        catalog_preferences=preferences or None,
        preference_provenance=provenance,
        clarifications=clarifications,
        ready_for_focused_catalog_check=can_query_catalog,
    )
