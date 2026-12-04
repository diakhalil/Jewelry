"""Fail-closed adapter for an injected typed Database Agent interface.

This module defines no Database Agent implementation and performs no SQL. The
injected catalog and inventory callables must return ``DatabaseEvidence`` from
an approved server-owned interface; prose and untyped dictionaries are refused.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Callable

from .contracts import (
    DatabaseCatalogRequest,
    DatabaseEvidence,
    DatabaseInventoryRequest,
)
from .schemas import EvidenceSource


class DatabaseProviderError(RuntimeError):
    """Sanitized base error for typed Database Agent integration failures."""


class DatabaseProviderConfigurationError(DatabaseProviderError):
    """The required typed Database Agent callable is not configured."""


class DatabaseProviderResponseError(DatabaseProviderError):
    """The Database Agent response is not valid authoritative evidence."""


class DatabaseProviderExecutionError(DatabaseProviderError):
    """The injected Database Agent operation failed."""


class DatabaseAgentEvidenceProvider:
    """Adapt injected typed catalog and inventory operations to provider protocol."""

    def __init__(
        self,
        *,
        catalog_callable: Callable[[DatabaseCatalogRequest], Any] | None = None,
        inventory_callable: Callable[[DatabaseInventoryRequest], Any] | None = None,
    ) -> None:
        self._catalog_callable = catalog_callable
        self._inventory_callable = inventory_callable

    def catalog_candidates(self, request: DatabaseCatalogRequest) -> DatabaseEvidence:
        if not isinstance(request, DatabaseCatalogRequest):
            raise TypeError("catalog request must use the typed DatabaseCatalogRequest contract")
        for item in request.items:
            if item.confirmed_component_id is not None and not item.confirmed_component_id.strip():
                raise DatabaseProviderResponseError("Catalog request contains a blank confirmed component ID.")
            if not item.requested_attributes and item.confirmed_component_id is None:
                raise DatabaseProviderResponseError("Catalog request has no confirmed ID or requested attributes.")
        evidence = self._call(self._catalog_callable, request, "catalog")
        self._validate_common(evidence, request.request_fingerprint, "catalog")
        candidate_keys: list[tuple[str, str]] = []
        allowed_types = {item.component_type for item in request.items}
        for candidate in evidence.catalog_candidates:
            component_id = str(candidate.component_id).strip()
            if not component_id or candidate.component_type not in allowed_types:
                raise DatabaseProviderResponseError("Catalog evidence contains an invalid component identifier or type.")
            candidate_keys.append((candidate.component_type, component_id))
        if len(candidate_keys) != len(set(candidate_keys)):
            raise DatabaseProviderResponseError("Catalog evidence contains duplicate component records.")
        if evidence.components or evidence.unavailable_components or evidence.unresolved_components:
            raise DatabaseProviderResponseError("Catalog evidence contains fields from an unsupported operation.")
        return evidence

    def inventory_snapshot(self, request: DatabaseInventoryRequest) -> DatabaseEvidence:
        if not isinstance(request, DatabaseInventoryRequest):
            raise TypeError("inventory request must use the typed DatabaseInventoryRequest contract")
        evidence = self._call(self._inventory_callable, request, "inventory")
        self._validate_common(evidence, request.request_fingerprint, "inventory")
        expected_quantities: Counter[tuple[str, str]] = Counter()
        if request.material_id is not None:
            material_id = request.material_id.strip()
            if not material_id:
                raise DatabaseProviderResponseError("Inventory request contains a blank material ID.")
            expected_quantities[("material", material_id)] += 1
        for item in request.components:
            component_id = (item.component_id or "").strip()
            if (
                not component_id
                or item.quantity is None
                or isinstance(item.quantity, bool)
                or item.quantity < 1
            ):
                raise DatabaseProviderResponseError("Inventory request has an unresolved component ID or quantity.")
            expected_quantities[(item.component_type, component_id)] += item.quantity
        if not expected_quantities:
            raise DatabaseProviderResponseError("Inventory request contains no confirmed component IDs.")
        # The orchestrator sends already aggregated IDs; reject alternate or
        # duplicate request forms so the provider cannot query a different scope.
        input_keys = [(item.component_type, (item.component_id or "").strip()) for item in request.components]
        if len(input_keys) != len(set(input_keys)):
            raise DatabaseProviderResponseError("Inventory request contains duplicate component IDs; aggregate first.")

        row_keys: list[tuple[str, str]] = []
        for row in evidence.components:
            key = (row.component_type, str(row.component_id).strip())
            if not key[1]:
                raise DatabaseProviderResponseError("Inventory evidence contains a blank component ID.")
            row_keys.append(key)
            if row.component_type in {"stone", "charm"}:
                requested = expected_quantities.get(key)
                if requested is None or row.requested_quantity != requested or row.available_quantity is None:
                    raise DatabaseProviderResponseError("Inventory evidence does not attest to the exact requested quantity.")
        if len(row_keys) != len(set(row_keys)):
            raise DatabaseProviderResponseError("Inventory evidence contains duplicate component records.")
        if evidence.catalog_candidates:
            raise DatabaseProviderResponseError("Inventory evidence contains fields from an unsupported operation.")

        unavailable = self._references(evidence.unavailable_components)
        unresolved = self._references(evidence.unresolved_components)
        rows = set(row_keys)
        if (
            len(unavailable) != len(evidence.unavailable_components)
            or len(unresolved) != len(evidence.unresolved_components)
            or rows.intersection(unavailable | unresolved)
            or unavailable.intersection(unresolved)
            or rows | unavailable | unresolved != set(expected_quantities)
        ):
            raise DatabaseProviderResponseError("Inventory evidence does not cover exactly the requested component IDs.")
        return evidence

    def _call(self, operation: Callable[[Any], Any] | None, request: Any, kind: str) -> DatabaseEvidence:
        if operation is None:
            raise DatabaseProviderConfigurationError(f"Typed Database Agent {kind} interface is unavailable.")
        try:
            evidence = operation(request.model_copy(deep=True))
        except Exception:
            # Never propagate DB, SQL, customer, or backend exception text.
            raise DatabaseProviderExecutionError(f"Typed Database Agent {kind} operation failed.") from None
        if not isinstance(evidence, DatabaseEvidence):
            raise DatabaseProviderResponseError(f"Database Agent {kind} response is not typed DatabaseEvidence.")
        return evidence

    @staticmethod
    def _validate_common(evidence: DatabaseEvidence, request_fingerprint: str, operation: str) -> None:
        if evidence.source != EvidenceSource.DATABASE_AGENT or evidence.operation != operation:
            raise DatabaseProviderResponseError("Database evidence source or operation did not match the request.")
        if evidence.request_fingerprint != request_fingerprint:
            raise DatabaseProviderResponseError("Database evidence request fingerprint did not match.")
        if not evidence.is_authoritative or not evidence.is_current:
            raise DatabaseProviderResponseError("Database evidence is stale or not authoritative.")
        if evidence.query_status != "succeeded" or not evidence.result_complete or evidence.truncated:
            raise DatabaseProviderResponseError("Database evidence query did not return a complete successful result.")

    @staticmethod
    def _references(items: list[Any]) -> set[tuple[str, str]]:
        refs: set[tuple[str, str]] = set()
        for item in items:
            component_id = str(item.component_id).strip()
            key = (item.component_type, component_id)
            if not component_id or key in refs:
                return set()
            refs.add(key)
        return refs
