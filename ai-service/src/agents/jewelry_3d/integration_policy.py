"""Server-owned validation scope and evidence binding; no geometry algorithms."""
from __future__ import annotations

import re
from collections import Counter

from ..validation.schemas import ValidationCase, ValidationMode, ExpectedAssemblyComponent
from ..validation.supervisor_adapter import complete_case_from_requirements_brief


# Conservative validation triggers, not product selection or recommendations.
# Scope belongs to the server; a model flag cannot expand or relax it.
_APPROVAL = re.compile(
    r"\b(?:budget|afford\w*|price\w*|pricing|cost\w*|quote\w*|purchase\w*|"
    r"buy|checkout|catalog(?:ue)?|recommend\w*|approv\w*|inventory|availability|stock|dollars?|euros?|pounds?)\b|[$€£]|"
    r"\b(?:USD|EUR|GBP)\s*\d|\b(?:under|below|within)\s+\d|"
    r"\b(?:complete|full|commercial)\s+(?:design\s+)?validation\b", re.IGNORECASE,
)


def full_validation_required(state, result=None):
    if state.get("trusted_validation_inputs") is not None:
        return True
    if _APPROVAL.search(str(state.get("question", ""))):
        return True
    brief = state.get("requirements_brief") or {}
    if any(item.get("field") in {"budget", "budget_min", "budget_max"}
           and (item.get("value") not in (None, "") or item.get("amount") is not None)
           for item in brief.get("preferences", []) if isinstance(item, dict)):
        return True
    current = state.get("current_design") or {}
    if current.get("_requires_full_validation") is True:
        return True
    return False


def validation_case(state, design, assembly):
    """Bind accepted validation inputs and observed assembly to one design."""
    from .agent import load_manifest
    trusted = state.get("trusted_validation_inputs")
    if trusted is not None:
        if isinstance(trusted, dict):
            from ..validation.schemas import TrustedValidationInputs
            trusted = TrustedValidationInputs.model_validate(trusted)
        return ValidationCase(
            mode=ValidationMode.COMPLETE, catalog_requests=trusted.catalog_requests,
            inventory_request=trusted.inventory_request, pricing_request=trusted.pricing_request,
            three_d_configuration=trusted.confirmed_configuration,
            three_d_field_provenance=trusted.field_provenance,
            approved_adaptation_mappings=trusted.approved_adaptation_mappings,
            expected_assembly_components=trusted.expected_assembly_components,
            revision_attempts=trusted.revision_attempts, max_revision_attempts=trusted.max_revision_attempts,
            previous_invalid_configuration=trusted.previous_invalid_configuration,
            previous_invalid_assembly_components=trusted.previous_invalid_assembly_components,
        )
    configuration = design.model_dump()
    saved_design = state.get("current_design") or {}
    pending = any(saved_design.get(key) for key in (
        "pending_3d_field", "awaiting_confirmation", "awaiting_ring_size", "_pending_design_changes",
    ))
    unchanged = not pending and all(saved_design.get(key) == value for key, value in configuration.items())
    case = complete_case_from_requirements_brief(
        state.get("requirements_brief"), configuration if unchanged else None,
    ) or ValidationCase(mode=ValidationMode.COMPLETE)
    roles = {item["component_id"]: item["role"] for item in load_manifest()["components"]}
    counts = Counter(item.component_id for item in assembly.transforms)
    return case.model_copy(update={
        "three_d_configuration": configuration,
        "expected_assembly_components": [ExpectedAssemblyComponent(
            component_type="stone" if roles[key] == "gemstone" else "material",
            component_id=key, quantity=count,
        ) for key, count in counts.items()],
    })


def validation_binding(state, design, assembly, decision):
    if design is None or assembly is None or decision is None:
        return None
    case = validation_case(state, design, assembly)
    if case.three_d_configuration != design.model_dump() or case.request_fingerprint != decision.request_fingerprint:
        return None
    return {"design": design.model_dump(), "request_fingerprint": decision.request_fingerprint}


def check_assembly(design, assembly):
    """Compare with the existing planner; do not duplicate its calculations."""
    from .agent import plan_assembly, load_manifest, unsupported_template_fields
    if unsupported_template_fields(design):
        raise ValueError("unsupported_dimensions")
    if assembly is None:
        raise ValueError("missing_assembly")
    expected = plan_assembly(design.model_dump(), load_manifest()["components"])
    if expected.model_dump() != assembly.model_dump():
        raise ValueError("assembly_design_mismatch")
