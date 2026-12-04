"""Typed validation evidence produced by existing 3D manifest/planner logic."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import ValidationError

from ..validation.contracts import (
    AssemblyComponentEvidence,
    ThreeDConfigurationEvidence,
    ThreeDConfigurationRequest,
)
from ..validation.fingerprints import fingerprint_payload
from ..validation.schemas import EvidenceSource
from .agent import (
    CandidateJewelryDesign,
    _compatible_components,
    plan_assembly,
    unsupported_template_fields,
)


class ThreeDEvidenceError(RuntimeError):
    """Sanitized failure to produce evidence for the supplied configuration."""


_REQUIRED_CONFIGURATION_FIELDS = {
    "kind", "style", "metal", "gem", "gemstone_shape", "gemstone_size_mm",
    "band_width_mm", "band_thickness_mm", "prong_count", "stone_count",
    "diamond_color",
}


def validate_configuration_evidence(
    request: ThreeDConfigurationRequest,
) -> ThreeDConfigurationEvidence:
    """Evaluate one trusted, confirmed request without invoking the chat/LLM path.

    This function must be registered as the server-owned callable injected into
    ThreeDAgentEvidenceProvider. Caller-facing agent behavior remains unchanged.
    """
    if not isinstance(request, ThreeDConfigurationRequest):
        raise ThreeDEvidenceError("Typed 3D configuration request required.")
    expected_fingerprint = fingerprint_payload({
        "configuration": request.configuration,
        "expected_assembly_components": [
            item.model_dump(mode="json") for item in request.expected_assembly_components
        ],
    })
    if request.configuration_fingerprint != expected_fingerprint:
        raise ThreeDEvidenceError("Configuration fingerprint does not match request inputs.")

    config = request.configuration
    missing = sorted(_REQUIRED_CONFIGURATION_FIELDS - config.keys())
    if "kind" in config:
        size_field = "ring_size" if config["kind"] == "ring" else "bracelet_diameter_mm"
        if size_field not in config:
            missing.append(size_field)
    if missing:
        raise ThreeDEvidenceError("Confirmed configuration is incomplete.")
    try:
        design = CandidateJewelryDesign.model_validate(config)
        compatible = _compatible_components(design)
        if not compatible:
            raise ThreeDEvidenceError("No approved manifest components support this configuration.")
        assembly = plan_assembly(design.model_dump(mode="python"), compatible)
    except ThreeDEvidenceError:
        raise
    except (ValidationError, ValueError, RuntimeError, KeyError, TypeError):
        raise ThreeDEvidenceError("Manifest compatibility or assembly planning failed.") from None

    unsupported = unsupported_template_fields(design)
    planned = Counter(transform.component_id for transform in assembly.transforms)
    expected_by_id: dict[str, list] = {}
    for item in request.expected_assembly_components:
        expected_by_id.setdefault(item.component_id, []).append(item)

    unresolved: list[str] = []
    actual_components: list[AssemblyComponentEvidence] = []
    exact_mapping = True
    for component_id, quantity in sorted(planned.items()):
        matches = expected_by_id.get(component_id, [])
        if len(matches) != 1:
            exact_mapping = False
            unresolved.append(component_id)
            continue
        actual_components.append(AssemblyComponentEvidence(
            component_type=matches[0].component_type,
            component_id=component_id,
            quantity=quantity,
        ))

    expected_counts: Counter[tuple[str, str]] = Counter()
    actual_counts: Counter[tuple[str, str]] = Counter()
    for item in request.expected_assembly_components:
        expected_counts[(item.component_type, item.component_id)] += item.quantity
    for item in actual_components:
        actual_counts[(item.component_type, item.component_id)] += item.quantity

    complete = bool(request.expected_assembly_components) and exact_mapping and not unresolved
    assembly_valid = actual_counts == expected_counts if complete else None
    if not complete and request.expected_assembly_components:
        unresolved.extend(
            item.component_id for item in request.expected_assembly_components
            if item.component_id not in planned
        )
    if not assembly_valid and complete:
        unsupported.append("expected_assembly_components")

    now = datetime.now(timezone.utc)
    return ThreeDConfigurationEvidence(
        evidence_id=uuid4().hex,
        request_fingerprint=request.request_fingerprint,
        observed_at=now,
        is_authoritative=True,
        is_current=True,
        source=EvidenceSource.THREE_D_AGENT,
        configuration_fingerprint=request.configuration_fingerprint,
        compatible=not unsupported_template_fields(design),
        unsupported_fields=sorted(set(unsupported)),
        unresolved_mappings=sorted(set(unresolved)),
        assembly_valid=assembly_valid,
        assembly_evidence_complete=complete,
        assembly_components=actual_components,
    )
