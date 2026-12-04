"""Mocked typed-interface tests for the Database Agent evidence adapter."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.validation.contracts import (  # noqa: E402
    CatalogCandidate,
    DatabaseCatalogRequest,
    DatabaseComponentEvidence,
    DatabaseEvidence,
    DatabaseInventoryRequest,
    CatalogLookupRequest,
)
from agents.validation.database_provider import (  # noqa: E402
    DatabaseAgentEvidenceProvider,
    DatabaseProviderConfigurationError,
    DatabaseProviderExecutionError,
    DatabaseProviderResponseError,
)
from agents.validation.schemas import EvidenceSource, RequestedComponent  # noqa: E402


NOW = datetime.now(timezone.utc)


def catalog_request():
    return DatabaseCatalogRequest(
        request_fingerprint="cat-request-1",
        items=[CatalogLookupRequest(
            component_type="stone",
            requested_attributes={"gem": "mock-gem"},
        )],
    )


def catalog_evidence(request, **overrides):
    data = dict(
        evidence_id="mock-catalog-evidence",
        request_fingerprint=request.request_fingerprint,
        observed_at=NOW,
        is_authoritative=True,
        is_current=True,
        operation="catalog",
        query_status="succeeded",
        catalog_candidates=[CatalogCandidate(
            component_id="stone-mock-1",
            component_type="stone",
            attributes={"gem": "mock-gem"},
        )],
        result_complete=True,
    )
    data.update(overrides)
    return DatabaseEvidence(**data)


def inventory_request():
    return DatabaseInventoryRequest(
        request_fingerprint="inv-request-1",
        material_id="material-mock-1",
        components=[RequestedComponent(
            component_type="stone", component_id="stone-mock-1", quantity=3,
        )],
    )


def inventory_evidence(request, **overrides):
    data = dict(
        evidence_id="mock-inventory-evidence",
        request_fingerprint=request.request_fingerprint,
        observed_at=NOW,
        is_authoritative=True,
        is_current=True,
        operation="inventory",
        query_status="succeeded",
        components=[
            DatabaseComponentEvidence(
                component_id="material-mock-1", component_type="material",
            ),
            DatabaseComponentEvidence(
                component_id="stone-mock-1", component_type="stone",
                requested_quantity=3, available_quantity=5,
            ),
        ],
        result_complete=True,
    )
    data.update(overrides)
    return DatabaseEvidence(**data)


def test_catalog_invokes_typed_callable_with_copy_and_returns_typed_evidence():
    request = catalog_request()
    seen = []
    evidence = catalog_evidence(request)
    provider = DatabaseAgentEvidenceProvider(catalog_callable=lambda arg: seen.append(arg) or evidence)
    result = provider.catalog_candidates(request)
    assert result is evidence
    assert seen[0] == request
    assert seen[0] is not request


@pytest.mark.parametrize("response", [
    "The exact item is available.",
    {"query_status": "succeeded", "component_id": "invented"},
])
def test_catalog_rejects_prose_and_untyped_structures(response):
    provider = DatabaseAgentEvidenceProvider(catalog_callable=lambda _request: response)
    with pytest.raises(DatabaseProviderResponseError, match="typed DatabaseEvidence"):
        provider.catalog_candidates(catalog_request())


def test_missing_catalog_callable_fails_closed():
    with pytest.raises(DatabaseProviderConfigurationError):
        DatabaseAgentEvidenceProvider().catalog_candidates(catalog_request())


@pytest.mark.parametrize("changes", [
    {"query_status": "failed"},
    {"query_status": "partial"},
    {"result_complete": False},
    {"truncated": True},
    {"is_current": False},
    {"is_authoritative": False},
    {"request_fingerprint": "another-request"},
    {"operation": "inventory"},
    {"source": EvidenceSource.PRICING_SERVICE},
])
def test_catalog_rejects_failed_stale_mismatched_or_incomplete_evidence(changes):
    request = catalog_request()
    response = catalog_evidence(request, **changes)
    with pytest.raises(DatabaseProviderResponseError):
        DatabaseAgentEvidenceProvider(catalog_callable=lambda _request: response).catalog_candidates(request)


def test_catalog_rejects_duplicate_or_unrequested_component_candidates():
    request = catalog_request()
    original = catalog_evidence(request).catalog_candidates[0]
    duplicates = catalog_evidence(request, catalog_candidates=[original, original])
    with pytest.raises(DatabaseProviderResponseError, match="duplicate"):
        DatabaseAgentEvidenceProvider(catalog_callable=lambda _request: duplicates).catalog_candidates(request)
    unexpected = catalog_evidence(request, catalog_candidates=[CatalogCandidate(
        component_id="charm-mock-1", component_type="charm",
    )])
    with pytest.raises(DatabaseProviderResponseError, match="identifier or type"):
        DatabaseAgentEvidenceProvider(catalog_callable=lambda _request: unexpected).catalog_candidates(request)


def test_inventory_accepts_exact_component_ids_and_quantities():
    request = inventory_request()
    evidence = inventory_evidence(request)
    result = DatabaseAgentEvidenceProvider(inventory_callable=lambda _request: evidence).inventory_snapshot(request)
    assert result is evidence


@pytest.mark.parametrize("changes", [
    {"query_status": "failed"},
    {"result_complete": False},
    {"truncated": True},
    {"is_current": False},
    {"request_fingerprint": "stale"},
    {"components": [DatabaseComponentEvidence(
        component_id="stone-mock-1", component_type="stone",
        requested_quantity=2, available_quantity=5,
    )]},
    {"components": [DatabaseComponentEvidence(
        component_id="stone-mock-1", component_type="stone",
        requested_quantity=3, available_quantity=None,
    )]},
    {"components": [
        DatabaseComponentEvidence(component_id="material-mock-1", component_type="material"),
        DatabaseComponentEvidence(component_id="stone-mock-1", component_type="stone", requested_quantity=3, available_quantity=5),
        DatabaseComponentEvidence(component_id="unexpected", component_type="charm", requested_quantity=1, available_quantity=1),
    ]},
])
def test_inventory_rejects_incomplete_mismatched_or_invalid_quantities(changes):
    request = inventory_request()
    evidence = inventory_evidence(request, **changes)
    with pytest.raises(DatabaseProviderResponseError):
        DatabaseAgentEvidenceProvider(inventory_callable=lambda _request: evidence).inventory_snapshot(request)


def test_inventory_rejects_duplicate_ids_and_missing_coverage():
    request = inventory_request()
    evidence = inventory_evidence(request, components=[])
    with pytest.raises(DatabaseProviderResponseError, match="exactly"):
        DatabaseAgentEvidenceProvider(inventory_callable=lambda _request: evidence).inventory_snapshot(request)

    repeated = request.model_copy(update={"components": [*request.components, request.components[0]]})
    with pytest.raises(DatabaseProviderResponseError, match="duplicate"):
        DatabaseAgentEvidenceProvider(inventory_callable=lambda _request: inventory_evidence(request)).inventory_snapshot(repeated)


def test_explicit_unavailable_component_is_preserved_without_treating_failure_as_unavailable():
    request = inventory_request()
    evidence = inventory_evidence(
        request,
        components=[DatabaseComponentEvidence(component_id="material-mock-1", component_type="material")],
        unavailable_components=[{"component_type": "stone", "component_id": "stone-mock-1"}],
    )
    result = DatabaseAgentEvidenceProvider(inventory_callable=lambda _request: evidence).inventory_snapshot(request)
    assert result.unavailable_components[0].component_id == "stone-mock-1"


def test_callable_exception_is_sanitized():
    secret = "raw SQL and customer content"

    def fail(_request):
        raise RuntimeError(secret)

    with pytest.raises(DatabaseProviderExecutionError) as raised:
        DatabaseAgentEvidenceProvider(catalog_callable=fail).catalog_candidates(catalog_request())
    assert secret not in str(raised.value)
