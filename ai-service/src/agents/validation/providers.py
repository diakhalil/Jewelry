"""Interfaces and trust requirements for approved evidence providers.

Provider instances must be constructed only by server-owned application
configuration. Never accept provider objects, credentials, database handles,
or implementation selectors from AgentState, an HTTP payload, or an LLM tool
argument. Keep secrets in the existing server secret/configuration layer and
pass only canonical typed requests to providers. Providers must return bounded
typed evidence, bind it to the supplied canonical fingerprints, set freshness
only under their approved policy, and raise or mark failed/partial execution
instead of representing it as unavailable inventory. Log only lifecycle
metadata and sanitized error types.

Implementations belong to the Database Agent, 3D Configuration Agent, and
backend pricing owner. Validation never opens a database connection or
calculates design prices.
"""

from __future__ import annotations

from typing import Protocol

from .contracts import (
    DatabaseCatalogRequest,
    DatabaseEvidence,
    DatabaseInventoryRequest,
    PricingEvidence,
    PricingRequest,
    ThreeDConfigurationEvidence,
    ThreeDConfigurationRequest,
)


class DatabaseEvidenceProvider(Protocol):
    def catalog_candidates(self, request: DatabaseCatalogRequest) -> DatabaseEvidence | None:
        """Return bounded catalog candidates plus completeness/provenance."""

    def inventory_snapshot(self, request: DatabaseInventoryRequest) -> DatabaseEvidence | None:
        """Return exact component IDs and quantities from an approved DB interface."""


class PricingEvidenceProvider(Protocol):
    def preview_price(self, request: PricingRequest) -> PricingEvidence | None:
        """Return a read-only backend quote for this exact design fingerprint."""


class ThreeDEvidenceProvider(Protocol):
    def validate_configuration(
        self, request: ThreeDConfigurationRequest,
    ) -> ThreeDConfigurationEvidence | None:
        """Return the 3D Agent's compatibility and assembly evidence."""
