"""Evidence contracts expected from external validation providers.

These are interface specifications only. No upstream tool or service is
implemented or invoked by this module.
"""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import Field, StrictInt, StrictStr, field_validator

from .schemas import EvidenceRecord, EvidenceSource, ExpectedAssemblyComponent, RequestedComponent, StrictModel


class EvidenceRequest(StrictModel):
    request_fingerprint: str = Field(min_length=1, max_length=128)


class CatalogLookupRequest(StrictModel):
    component_type: Literal["material", "stone", "charm"]
    requested_attributes: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    confirmed_component_id: str | None = Field(default=None, max_length=160)


class DatabaseCatalogRequest(EvidenceRequest):
    items: list[CatalogLookupRequest] = Field(min_length=1, max_length=100)


class DatabaseInventoryRequest(EvidenceRequest):
    material_id: str | None = Field(default=None, max_length=160)
    components: list[RequestedComponent] = Field(default_factory=list, max_length=100)


class PricingRequest(EvidenceRequest):
    design_fingerprint: str = Field(min_length=1, max_length=128)
    design: dict[str, Any]
    budget: float | None = Field(default=None, ge=0)
    budget_currency: str | None = Field(default=None, max_length=12)

    @field_validator("budget", mode="before")
    @classmethod
    def reject_boolean_budget(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("budget must be numeric, not boolean")
        return value

    @field_validator("budget")
    @classmethod
    def finite_budget(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("budget must be finite")
        return value


class ThreeDConfigurationRequest(EvidenceRequest):
    configuration_fingerprint: str = Field(min_length=1, max_length=128)
    configuration: dict[str, Any]
    expected_assembly_components: list[ExpectedAssemblyComponent] = Field(default_factory=list, max_length=100)


class DatabaseComponentEvidence(StrictModel):
    component_id: StrictStr | StrictInt
    component_type: Literal["material", "stone", "charm"]
    requested_quantity: StrictInt | None = Field(default=None, ge=1)
    available_quantity: StrictInt | None = Field(default=None, ge=0)


class ComponentReference(StrictModel):
    component_type: Literal["material", "stone", "charm"]
    component_id: StrictStr | StrictInt


class AssemblyComponentEvidence(ExpectedAssemblyComponent):
    """Exact component membership and quantity in the validated assembly."""


class CatalogCandidate(StrictModel):
    component_id: StrictStr | StrictInt
    component_type: Literal["material", "stone", "charm"]
    attributes: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class DatabaseEvidence(EvidenceRecord):
    """Structured catalog/inventory result; never include generated SQL or raw rows."""

    source: EvidenceSource = EvidenceSource.DATABASE_AGENT
    operation: Literal["catalog", "inventory"]
    query_status: Literal["not_run", "succeeded", "partial", "failed"] = "not_run"
    components: list[DatabaseComponentEvidence] = Field(default_factory=list, max_length=100)
    catalog_candidates: list[CatalogCandidate] = Field(default_factory=list, max_length=500)
    result_complete: bool = False
    truncated: bool = False
    unavailable_components: list[ComponentReference] = Field(default_factory=list, max_length=100)
    unresolved_components: list[ComponentReference] = Field(default_factory=list, max_length=100)


class ThreeDConfigurationEvidence(EvidenceRecord):
    """Outcome and provenance from the 3D Configuration Agent."""

    source: EvidenceSource = EvidenceSource.THREE_D_AGENT
    configuration_fingerprint: str = Field(min_length=1, max_length=128)
    compatible: bool
    unsupported_fields: list[str] = Field(default_factory=list, max_length=50)
    unresolved_mappings: list[str] = Field(default_factory=list, max_length=50)
    assembly_valid: bool | None = None
    assembly_evidence_complete: bool = False
    assembly_components: list[AssemblyComponentEvidence] = Field(default_factory=list, max_length=100)


class PricingEvidence(EvidenceRecord):
    """Authoritative price preview for the exact request and stated budget."""

    source: EvidenceSource = EvidenceSource.PRICING_SERVICE
    design_fingerprint: str = Field(min_length=1, max_length=128)
    computed_total: float = Field(ge=0)
    currency: str | None = Field(default=None, max_length=12)
    budget: float | None = Field(default=None, ge=0)
    budget_currency: str | None = Field(default=None, max_length=12)

    @field_validator("computed_total", "budget", mode="before")
    @classmethod
    def reject_boolean_price_values(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("pricing values must be numeric, not boolean")
        return value

    @field_validator("computed_total", "budget")
    @classmethod
    def finite_pricing_values(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("pricing values must be finite")
        return value
