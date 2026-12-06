"""Typed validation provider interfaces and their fail-closed adapters.

Provider instances are constructed only from server-owned configuration.
They accept typed requests and return bounded, fingerprint-bound evidence.
"""

from __future__ import annotations

import json
import math
import os
import uuid
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from pydantic import ValidationError

from .contracts import (
    DatabaseCatalogRequest,
    DatabaseComponentEvidence,
    DatabaseEvidence,
    DatabaseInventoryRequest,
    PricingEvidence,
    PricingRequest,
    ThreeDConfigurationEvidence,
    ThreeDConfigurationRequest,
)
from .fingerprints import fingerprint_payload
from .schemas import EvidenceSource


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


class PricingProviderError(RuntimeError):
    """Base sanitized error for the optional pricing integration."""


class PricingProviderConfigurationError(PricingProviderError):
    """The approved preview endpoint is not configured correctly."""


class PricingProviderRequestError(PricingProviderError):
    """The preview request failed or timed out."""


class PricingProviderResponseError(PricingProviderError):
    """The preview response cannot safely support a pricing decision."""


class BackendPricingEvidenceProvider:
    """Call only the server-approved preview URL; never create/reserve items.

    The endpoint may be passed explicitly or through
    ``SHECRAFT_PRICING_PREVIEW_URL``. No URL is assumed. The request fingerprints
    are sent as correlation headers and locally attached to the synchronous
    response. If the service echoes either fingerprint, it must match exactly.
    """

    MAX_TIMEOUT_SECONDS = 10.0
    MAX_RESPONSE_BYTES = 64 * 1024

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        timeout: float = 5.0,
        currency_verifier: Callable[[str], bool] | None = None,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self.endpoint = (endpoint or os.getenv("SHECRAFT_PRICING_PREVIEW_URL") or "").strip()
        if not math.isfinite(timeout) or timeout <= 0 or timeout > self.MAX_TIMEOUT_SECONDS:
            raise ValueError("timeout must be positive and no greater than 10 seconds")
        self.timeout = float(timeout)
        self._currency_verifier = currency_verifier
        self._opener = opener or urlopen

    def preview_price(self, request: PricingRequest) -> PricingEvidence:
        if not self.endpoint:
            raise PricingProviderConfigurationError("Approved price preview endpoint is not configured.")
        parsed = urlsplit(self.endpoint)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise PricingProviderConfigurationError("Approved price preview endpoint is invalid.")

        expected_design_fingerprint = fingerprint_payload({"design": request.design})
        if request.design_fingerprint != expected_design_fingerprint:
            raise PricingProviderRequestError("Pricing request design fingerprint does not match its design.")

        payload = json.dumps(request.design, separators=(",", ":"), allow_nan=False).encode("utf-8")
        http_request = Request(
            self.endpoint,
            data=payload,
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-Request-Fingerprint": request.request_fingerprint,
                "X-Design-Fingerprint": request.design_fingerprint,
            },
        )
        try:
            with self._opener(http_request, timeout=self.timeout) as response:
                status = getattr(response, "status", 200)
                if not 200 <= status < 300:
                    raise PricingProviderRequestError("Price preview returned an unsuccessful HTTP status.")
                raw = response.read(self.MAX_RESPONSE_BYTES + 1)
        except PricingProviderError:
            raise
        except HTTPError:
            # Do not include URL, error body, headers, or backend exception text.
            raise PricingProviderRequestError("Price preview returned an unsuccessful HTTP status.") from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise PricingProviderRequestError("Price preview request failed.") from None

        if len(raw) > self.MAX_RESPONSE_BYTES:
            raise PricingProviderResponseError("Price preview response exceeded the size limit.")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise PricingProviderResponseError("Price preview response was not valid JSON.") from None
        if not isinstance(data, dict):
            raise PricingProviderResponseError("Price preview response must be a JSON object.")

        echoed_request = data.get("requestFingerprint", data.get("request_fingerprint"))
        echoed_design = data.get("designFingerprint", data.get("design_fingerprint"))
        if echoed_request is not None and echoed_request != request.request_fingerprint:
            raise PricingProviderResponseError("Price preview request fingerprint did not match.")
        if echoed_design is not None and echoed_design != request.design_fingerprint:
            raise PricingProviderResponseError("Price preview design fingerprint did not match.")

        amount = data.get("computedPrice", data.get("computed_total"))
        currency = data.get("currency")
        breakdown = data.get("breakdown")
        if (
            isinstance(amount, bool)
            or not isinstance(amount, (int, float))
            or not math.isfinite(amount)
            or amount < 0
        ):
            raise PricingProviderResponseError("Price preview did not return a valid total.")
        if not isinstance(currency, str) or not currency.strip() or len(currency.strip()) > 12:
            raise PricingProviderResponseError("Price preview did not define a usable currency.")
        if not isinstance(breakdown, dict):
            raise PricingProviderResponseError("Price preview did not return a valid breakdown.")
        if self._currency_verifier is None:
            raise PricingProviderConfigurationError("Approved currency verification policy is not configured.")
        try:
            currency_approved = self._currency_verifier(currency.strip()) is True
        except Exception:
            raise PricingProviderConfigurationError("Approved currency verification failed.") from None
        if not currency_approved:
            raise PricingProviderResponseError("Price preview currency is not approved.")
        try:
            return PricingEvidence(
                evidence_id=f"price-preview-{uuid.uuid4().hex}",
                request_fingerprint=request.request_fingerprint,
                observed_at=datetime.now(timezone.utc),
                is_authoritative=True,
                is_current=True,
                design_fingerprint=request.design_fingerprint,
                computed_total=amount,
                currency=currency.strip(),
                budget=request.budget,
                budget_currency=request.budget_currency,
            )
        except (ValidationError, TypeError, ValueError):
            raise PricingProviderResponseError("Price preview response did not satisfy the evidence contract.") from None


class ThreeDProviderError(RuntimeError):
    """Sanitized base error for the optional 3D evidence integration."""


class ThreeDProviderConfigurationError(ThreeDProviderError):
    """The approved typed 3D Agent callable is not configured."""


class ThreeDProviderExecutionError(ThreeDProviderError):
    """The injected 3D Agent operation failed."""


class ThreeDProviderResponseError(ThreeDProviderError):
    """The 3D Agent response cannot support a validation decision."""


class ThreeDAgentEvidenceProvider:
    """Adapt one injected typed 3D validation callable to the provider protocol."""

    def __init__(self, validate_configuration_callable: Callable[[ThreeDConfigurationRequest], Any] | None = None):
        self._validate_configuration_callable = validate_configuration_callable

    def validate_configuration(self, request: ThreeDConfigurationRequest) -> ThreeDConfigurationEvidence:
        if not isinstance(request, ThreeDConfigurationRequest):
            raise TypeError("3D request must use the typed ThreeDConfigurationRequest contract")
        if not request.expected_assembly_components:
            raise ThreeDProviderResponseError("3D request is missing the exact expected assembly components.")
        expected_fingerprint = fingerprint_payload({
            "configuration": request.configuration,
            "expected_assembly_components": [
                item.model_dump(mode="json") for item in request.expected_assembly_components
            ],
        })
        if request.configuration_fingerprint != expected_fingerprint:
            raise ThreeDProviderResponseError("3D request configuration fingerprint did not match its inputs.")
        if self._validate_configuration_callable is None:
            raise ThreeDProviderConfigurationError("Approved typed 3D Configuration Agent interface is unavailable.")
        try:
            evidence = self._validate_configuration_callable(request.model_copy(deep=True))
        except Exception:
            # Do not propagate prompts, customer fields, or provider exception details.
            raise ThreeDProviderExecutionError("3D Configuration Agent validation failed.") from None
        if not isinstance(evidence, ThreeDConfigurationEvidence):
            raise ThreeDProviderResponseError("3D Agent response is not typed ThreeDConfigurationEvidence.")
        if (
            type(evidence.is_authoritative) is not bool
            or type(evidence.is_current) is not bool
            or type(evidence.compatible) is not bool
            or type(evidence.assembly_evidence_complete) is not bool
            or type(evidence.assembly_valid) is not bool
        ):
            raise ThreeDProviderResponseError("3D Agent evidence contains malformed boolean outcomes.")
        try:
            # Revalidate even if the callable used model_construct/model_copy.
            evidence = ThreeDConfigurationEvidence.model_validate(evidence.model_dump(mode="python"))
        except (ValidationError, TypeError, ValueError):
            raise ThreeDProviderResponseError("3D Agent evidence is malformed.") from None

        if (
            evidence.source != EvidenceSource.THREE_D_AGENT
            or evidence.request_fingerprint != request.request_fingerprint
            or evidence.configuration_fingerprint != request.configuration_fingerprint
            or not evidence.evidence_id.strip()
            or evidence.is_authoritative is not True
            or evidence.is_current is not True
        ):
            raise ThreeDProviderResponseError("3D evidence is stale, mismatched, or not authoritative for this request.")
        observed_at = evidence.observed_at
        if (
            observed_at.tzinfo is None
            or observed_at.utcoffset() is None
            or observed_at.astimezone(timezone.utc) > datetime.now(timezone.utc)
        ):
            raise ThreeDProviderResponseError("3D evidence timestamp is invalid or in the future.")
        if not isinstance(evidence.compatible, bool):
            raise ThreeDProviderResponseError("3D evidence has no explicit compatibility outcome.")
        if evidence.assembly_valid is None or not isinstance(evidence.assembly_valid, bool):
            raise ThreeDProviderResponseError("3D evidence has no explicit assembly validation outcome.")
        if evidence.assembly_evidence_complete is not True:
            raise ThreeDProviderResponseError("3D evidence does not establish assembly completeness.")

        expected: Counter[tuple[str, str]] = Counter()
        actual: Counter[tuple[str, str]] = Counter()
        for item in request.expected_assembly_components:
            component_id = item.component_id.strip()
            if not component_id or isinstance(item.quantity, bool) or item.quantity < 1:
                raise ThreeDProviderResponseError("3D request contains invalid expected component evidence.")
            expected[(item.component_type, component_id)] += item.quantity
        for item in evidence.assembly_components:
            component_id = str(item.component_id).strip()
            if not component_id or isinstance(item.quantity, bool) or item.quantity < 1:
                raise ThreeDProviderResponseError("3D evidence contains an invalid assembly component.")
            actual[(item.component_type, component_id)] += item.quantity
        # A completed valid assembly must exactly equal the requested manifest.
        # Invalid assemblies remain typed failure evidence for deterministic
        # revision routing; their compatibility/geometry rules stay upstream.
        if evidence.assembly_valid is True and actual != expected:
            raise ThreeDProviderResponseError("Validated assembly does not match exact expected component IDs and quantities.")
        return evidence
