"""Typed contracts for deterministic jewelry validation decisions.

These models describe evidence. They do not perform catalog, inventory, 3D, or
pricing checks and intentionally contain no inferred business defaults.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StrictInt, field_validator


class CheckName(StrEnum):
    CATALOG = "catalog"
    INVENTORY = "inventory"
    COMPATIBILITY = "compatibility"
    ADAPTATION = "adaptation"
    PRICE = "price"


class CheckStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    CLARIFICATION_REQUIRED = "clarification_required"
    TECHNICAL_ERROR = "technical_error"
    SKIPPED = "skipped"


class DecisionRoute(StrEnum):
    APPROVED = "approved"
    FOCUSED_CHECK_PASSED = "focused_check_passed"
    CLARIFICATION_REQUIRED = "clarification_required"
    REVISION_REQUIRED = "revision_required"
    TECHNICAL_ERROR = "technical_error"
    INCOMPLETE_VALIDATION = "incomplete_validation"
    RETRY_LIMIT_REACHED = "retry_limit_reached"


class EvidenceSource(StrEnum):
    DATABASE_AGENT = "database_agent"
    THREE_D_AGENT = "three_d_configuration_agent"
    PRICING_SERVICE = "approved_pricing_service"
    VALIDATION_ADAPTER = "validation_adapter"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidenceRecord(StrictModel):
    """Provenance metadata only; never sufficient by itself to pass a check.

    ``is_current`` is asserted by a server-owned source adapter under its
    approved freshness policy. Validation defines no freshness window.
    """

    source: EvidenceSource
    evidence_id: str = Field(min_length=1, max_length=160)
    request_fingerprint: str = Field(min_length=1, max_length=128)
    observed_at: datetime
    is_authoritative: bool
    is_current: bool

    @field_validator("observed_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must include a timezone")
        return value.astimezone(timezone.utc)


class ClarificationRequest(StrictModel):
    code: str = Field(min_length=1, max_length=100)
    question: str = Field(min_length=1, max_length=1000)
    affected_fields: list[str] = Field(default_factory=list, max_length=30)
    customer_confirmation_required: bool = True


class RevisionFeedback(StrictModel):
    check: CheckName
    explanation: str = Field(min_length=1, max_length=1200)
    affected_fields: list[str] = Field(default_factory=list, max_length=30)
    suggested_actions: list[str] = Field(default_factory=list, max_length=12)
    customer_confirmation_required: bool = False


class CatalogCandidateSummary(StrictModel):
    """Candidate fields retained from a verified catalog evidence result."""

    component_id: str
    component_type: Literal["material", "stone", "charm"]
    attributes: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class CatalogMatchResult(StrictModel):
    component_type: Literal["material", "stone", "charm"]
    requested_attributes: dict[str, str | int | float | bool | None]
    status: Literal["matched", "ambiguous", "not_found"]
    selected_component_id: str | None = None
    candidates: list[CatalogCandidateSummary] = Field(default_factory=list, max_length=100)


class InventoryComponentResult(StrictModel):
    component_type: Literal["material", "stone", "charm"]
    component_id: str
    requested_quantity: StrictInt | None = Field(default=None, ge=1)
    available_quantity: StrictInt | None = Field(default=None, ge=0)
    exists: bool
    quantity_sufficient: bool | None = None


class CheckResult(StrictModel):
    check: CheckName
    status: CheckStatus
    evidence: EvidenceRecord | None = None
    message: str | None = Field(default=None, max_length=1200)
    clarification: ClarificationRequest | None = None
    revision_feedback: RevisionFeedback | None = None
    catalog_matches: list[CatalogMatchResult] = Field(default_factory=list)
    inventory_components: list[InventoryComponentResult] = Field(default_factory=list)
    computed_total: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, max_length=12)
    adaptation_result: "AdaptationResult | None" = None
    _validation_seal: str | None = PrivateAttr(default=None)

    def _mark_validated(self, proof: object) -> None:
        if proof is not _EVALUATOR_PROOF:
            raise PermissionError("Only an evidence evaluator can seal a check result.")
        self._validation_seal = _check_result_digest(self)

    def _is_validated(self) -> bool:
        return self._validation_seal is not None and self._validation_seal == _check_result_digest(self)


_EVALUATOR_PROOF = object()


def _check_result_digest(result: CheckResult) -> str:
    from .fingerprints import fingerprint_payload

    return fingerprint_payload(result.model_dump(mode="json"))


def _seal_check_result(result: CheckResult) -> CheckResult:
    """Mark evaluator-produced evidence outcomes for the decision boundary."""
    result._mark_validated(_EVALUATOR_PROOF)
    return result


class ValidationMode(StrEnum):
    FOCUSED = "focused"
    COMPLETE = "complete"


class ExpectedAssemblyComponent(StrictModel):
    component_type: Literal["material", "stone", "charm"]
    component_id: str = Field(min_length=1, max_length=160)
    quantity: StrictInt = Field(ge=1)

    @field_validator("component_id")
    @classmethod
    def non_blank_component_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("component_id must not be blank")
        return value


class ApprovedAdaptationMapping(StrictModel):
    """Server-owned exact mapping from an explicitly selected 3D field to catalog."""

    mapping_id: str = Field(min_length=1, max_length=160)
    source_path: str = Field(min_length=1, max_length=240)
    component_type: Literal["material", "stone", "charm"]
    catalog_field: str = Field(min_length=1, max_length=100)
    source_value: str | int | float | bool
    catalog_value: str | int | float | bool


class AdaptationResult(StrictModel):
    status: Literal["adapted", "clarification_required", "incomplete", "conflict"]
    catalog_requests: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    unresolved_fields: list[str] = Field(default_factory=list, max_length=100)
    conflicts: list[str] = Field(default_factory=list, max_length=100)


FULL_DESIGN_REQUIRED_CHECKS = (
    CheckName.CATALOG,
    CheckName.INVENTORY,
    CheckName.COMPATIBILITY,
    CheckName.ADAPTATION,
    CheckName.PRICE,
)


class TrustedValidationInputs(StrictModel):
    """Server assembled confirmed inputs; never source from HTTP or LLM output."""

    catalog_requests: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    inventory_request: InventoryCheckInput | None = None
    pricing_request: dict[str, Any] | None = None
    confirmed_configuration: dict[str, Any] | None = None
    field_provenance: dict[str, Literal["explicit", "conversation_default"]] = Field(default_factory=dict)
    approved_adaptation_mappings: list[ApprovedAdaptationMapping] = Field(default_factory=list, max_length=100)
    expected_assembly_components: list[ExpectedAssemblyComponent] = Field(default_factory=list, max_length=100)
    revision_attempts: int = Field(default=0, ge=0)
    max_revision_attempts: int = Field(default=3, ge=1)
    previous_invalid_configuration: dict[str, Any] | None = None
    previous_invalid_assembly_components: list[ExpectedAssemblyComponent] = Field(default_factory=list, max_length=100)


class ValidationRequest(StrictModel):
    """Internal deterministic plan/results; required checks come from app policy."""

    request_fingerprint: str = Field(min_length=1, max_length=128)
    mode: ValidationMode
    required_checks: list[CheckName] = Field(default_factory=list)
    checks: list[CheckResult] = Field(default_factory=list)
    revision_attempts: int = Field(default=0, ge=0)
    max_revision_attempts: int = Field(default=3, ge=1)
    configuration_fingerprint: str | None = Field(default=None, max_length=128)
    last_revision_configuration_fingerprint: str | None = Field(default=None, max_length=128)

    @field_validator("required_checks")
    @classmethod
    def unique_required_checks(cls, value: list[CheckName]) -> list[CheckName]:
        if len(value) != len(set(value)):
            raise ValueError("required_checks must not contain duplicates")
        return value


class ValidationDecision(StrictModel):
    route: DecisionRoute
    approved: bool
    complete_validation: bool
    request_fingerprint: str
    summary: str
    check_results: list[CheckResult] = Field(default_factory=list)
    clarifications: list[ClarificationRequest] = Field(default_factory=list)
    revision_feedback: list[RevisionFeedback] = Field(default_factory=list)
    revision_attempts: int = Field(ge=0)
    max_revision_attempts: int = Field(ge=1)
    repeated_unchanged_configuration: bool = False
    last_invalid_configuration_fingerprint: str | None = None


class RequestedComponent(StrictModel):
    component_type: Literal["stone", "charm"]
    component_id: str | None = Field(default=None, max_length=160)
    quantity: StrictInt | None = Field(default=None, ge=1)


class InventoryCheckInput(StrictModel):
    material_id: str | None = Field(default=None, max_length=160)
    components: list[RequestedComponent] = Field(default_factory=list, max_length=100)


class ValidationCase(StrictModel):
    """Canonical validation input; fingerprints are derived, never caller supplied.

    ``mode`` is policy metadata. Focused results can never approve a full design.
    Production code must create this model from server-owned confirmed state.
    """

    mode: ValidationMode
    catalog_requests: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    inventory_request: InventoryCheckInput | None = None
    pricing_request: dict[str, Any] | None = None
    three_d_configuration: dict[str, Any] | None = None
    three_d_field_provenance: dict[str, Literal["explicit", "conversation_default"]] = Field(default_factory=dict)
    approved_adaptation_mappings: list[ApprovedAdaptationMapping] = Field(default_factory=list, max_length=100)
    expected_assembly_components: list[ExpectedAssemblyComponent] = Field(default_factory=list, max_length=100)
    revision_attempts: int = Field(default=0, ge=0)
    max_revision_attempts: int = Field(default=3, ge=1)
    previous_invalid_configuration: dict[str, Any] | None = None
    previous_invalid_assembly_components: list[ExpectedAssemblyComponent] = Field(default_factory=list, max_length=100)

    @property
    def request_fingerprint(self) -> str:
        from .fingerprints import fingerprint_payload

        return fingerprint_payload({
            "catalog_requests": self.catalog_requests,
            "inventory_request": self.inventory_request.model_dump(mode="json") if self.inventory_request else None,
            "pricing_request": self.pricing_request,
            "three_d_configuration": self.three_d_configuration,
            "three_d_field_provenance": self.three_d_field_provenance,
            "approved_adaptation_mappings": [m.model_dump(mode="json") for m in self.approved_adaptation_mappings],
            "expected_assembly_components": [item.model_dump(mode="json") for item in self.expected_assembly_components],
        })

    @property
    def design_fingerprint(self) -> str | None:
        design = (self.pricing_request or {}).get("design")
        if not isinstance(design, dict):
            return None
        from .fingerprints import fingerprint_payload

        return fingerprint_payload({"design": design})

    @property
    def configuration_fingerprint(self) -> str | None:
        if self.three_d_configuration is None:
            return None
        from .fingerprints import fingerprint_payload

        return fingerprint_payload({
            "configuration": self.three_d_configuration,
            "expected_assembly_components": [item.model_dump(mode="json") for item in self.expected_assembly_components],
        })

    @property
    def last_revision_configuration_fingerprint(self) -> str | None:
        if self.previous_invalid_configuration is None:
            return None
        from .fingerprints import fingerprint_payload

        return fingerprint_payload({
            "configuration": self.previous_invalid_configuration,
            "expected_assembly_components": [
                item.model_dump(mode="json") for item in self.previous_invalid_assembly_components
            ],
        })
