"""Offline fixtures for Validation Agent V2 tests; no external services."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.validation.contracts import (  # noqa: E402
    AssemblyComponentEvidence,
    CatalogCandidate,
    ComponentReference,
    DatabaseComponentEvidence,
    DatabaseEvidence,
    PricingEvidence,
    ThreeDConfigurationEvidence,
)
from agents.validation.schemas import (  # noqa: E402
    CheckName,
    InventoryCheckInput,
    RequestedComponent,
    ValidationCase,
    ValidationMode,
    ValidationRequest,
)

OBSERVED = datetime(2026, 1, 1, tzinfo=timezone.utc)


def catalog_case(*, mode: ValidationMode = ValidationMode.FOCUSED, attrs=None) -> ValidationCase:
    return ValidationCase(
        mode=mode,
        catalog_requests=[{
            "component_type": "stone",
            "requested_attributes": attrs if attrs is not None else {"gem": "sapphire"},
        }],
    )


def catalog_evidence(case: ValidationCase, candidates=None, **overrides) -> DatabaseEvidence:
    values = dict(
        source="database_agent",
        evidence_id="db-catalog-1",
        request_fingerprint=case.request_fingerprint,
        observed_at=OBSERVED,
        is_authoritative=True,
        is_current=True,
        operation="catalog",
        query_status="succeeded",
        result_complete=True,
        catalog_candidates=candidates if candidates is not None else [
            CatalogCandidate(component_id="S-1", component_type="stone", attributes={"gem": "sapphire"})
        ],
    )
    values.update(overrides)
    return DatabaseEvidence(**values)


def inventory_case(components=None, *, material_id=None, mode=ValidationMode.FOCUSED) -> ValidationCase:
    return ValidationCase(
        mode=mode,
        inventory_request=InventoryCheckInput(
            material_id=material_id,
            components=components if components is not None else [
                RequestedComponent(component_type="stone", component_id="S-1", quantity=2)
            ],
        ),
    )


def inventory_evidence(case: ValidationCase, *, available=4, rows=None, unavailable=None, unresolved=None,
                       request_quantity=2, **overrides) -> DatabaseEvidence:
    inventory = case.inventory_request
    component_rows = rows if rows is not None else [
        DatabaseComponentEvidence(
            component_id="S-1", component_type="stone",
            requested_quantity=request_quantity, available_quantity=available,
        )
    ]
    values = dict(
        source="database_agent",
        evidence_id="db-inventory-1",
        request_fingerprint=case.request_fingerprint,
        observed_at=OBSERVED,
        is_authoritative=True,
        is_current=True,
        operation="inventory",
        query_status="succeeded",
        result_complete=True,
        components=component_rows,
        unavailable_components=unavailable or [],
        unresolved_components=unresolved or [],
    )
    if inventory and inventory.material_id:
        values["components"] = component_rows
    values.update(overrides)
    return DatabaseEvidence(**values)


def price_case(*, budget=100, budget_currency="USD", mode=ValidationMode.FOCUSED, design=None):
    return ValidationCase(
        mode=mode,
        pricing_request={
            "design": design if design is not None else {"confirmed_design": "test-fixture"},
            "budget": budget,
            "budget_currency": budget_currency,
        },
    )


def pricing_evidence(case: ValidationCase, *, total=80, currency="USD", **overrides):
    values = dict(
        source="approved_pricing_service",
        evidence_id="price-preview-1",
        request_fingerprint=case.request_fingerprint,
        observed_at=OBSERVED,
        is_authoritative=True,
        is_current=True,
        design_fingerprint=case.design_fingerprint,
        computed_total=total,
        currency=currency,
        budget=case.pricing_request.get("budget"),
        budget_currency=case.pricing_request.get("budget_currency"),
    )
    values.update(overrides)
    return PricingEvidence(**values)


def configuration_case(*, components=None, mode=ValidationMode.FOCUSED):
    from agents.validation.schemas import ExpectedAssemblyComponent

    return ValidationCase(
        mode=mode,
        three_d_configuration={"configuration": "confirmed-test-case"},
        expected_assembly_components=components if components is not None else [
            ExpectedAssemblyComponent(component_type="stone", component_id="S-1", quantity=1)
        ],
    )


def configuration_evidence(case: ValidationCase, *, compatible=True, assembly_valid=True,
                           components=None, **overrides):
    assembly_components = components if components is not None else [
        AssemblyComponentEvidence(component_type="stone", component_id="S-1", quantity=1)
    ]
    values = dict(
        source="three_d_configuration_agent",
        evidence_id="3d-validation-1",
        request_fingerprint=case.request_fingerprint,
        observed_at=OBSERVED,
        is_authoritative=True,
        is_current=True,
        configuration_fingerprint=case.configuration_fingerprint,
        compatible=compatible,
        assembly_valid=assembly_valid,
        assembly_evidence_complete=True,
        assembly_components=assembly_components,
    )
    values.update(overrides)
    return ThreeDConfigurationEvidence(**values)


def decision_request(case: ValidationCase, check: CheckName) -> ValidationRequest:
    return ValidationRequest(
        request_fingerprint=case.request_fingerprint,
        mode=case.mode,
        required_checks=[check],
        configuration_fingerprint=case.configuration_fingerprint,
    )
