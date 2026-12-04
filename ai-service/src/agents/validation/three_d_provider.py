"""Fail-closed adapter for an injected approved 3D Agent callable.

It validates evidence shape and request binding only. Compatibility and geometry
rules remain owned by the 3D Configuration Agent.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable

from pydantic import ValidationError

from .contracts import ThreeDConfigurationEvidence, ThreeDConfigurationRequest
from .fingerprints import fingerprint_payload
from .schemas import EvidenceSource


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
