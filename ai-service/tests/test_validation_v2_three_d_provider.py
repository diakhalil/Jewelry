"""Mocked typed-interface tests for the 3D evidence provider adapter."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.validation.contracts import (  # noqa: E402
    AssemblyComponentEvidence,
    ThreeDConfigurationEvidence,
    ThreeDConfigurationRequest,
)
from agents.validation.fingerprints import fingerprint_payload  # noqa: E402
from agents.validation.schemas import EvidenceSource, ExpectedAssemblyComponent  # noqa: E402
from agents.validation.three_d_provider import (  # noqa: E402
    ThreeDAgentEvidenceProvider,
    ThreeDProviderConfigurationError,
    ThreeDProviderExecutionError,
    ThreeDProviderResponseError,
)


NOW = datetime.now(timezone.utc)


def request(**overrides):
    configuration = {"mock_configuration": "confirmed"}
    expected = [ExpectedAssemblyComponent(
        component_type="stone", component_id="stone-mock-1", quantity=2,
    )]
    values = dict(
        request_fingerprint="request-3d-mock",
        configuration_fingerprint=fingerprint_payload({
            "configuration": configuration,
            "expected_assembly_components": [item.model_dump(mode="json") for item in expected],
        }),
        configuration=configuration,
        expected_assembly_components=expected,
    )
    values.update(overrides)
    return ThreeDConfigurationRequest(**values)


def evidence(req, **overrides):
    values = dict(
        evidence_id="mock-3d-evidence-1",
        request_fingerprint=req.request_fingerprint,
        observed_at=NOW,
        is_authoritative=True,
        is_current=True,
        configuration_fingerprint=req.configuration_fingerprint,
        compatible=True,
        assembly_valid=True,
        assembly_evidence_complete=True,
        assembly_components=[AssemblyComponentEvidence(
            component_type="stone", component_id="stone-mock-1", quantity=2,
        )],
    )
    values.update(overrides)
    return ThreeDConfigurationEvidence(**values)


def test_provider_invokes_approved_typed_callable_and_returns_bound_evidence():
    req = request()
    response = evidence(req)
    received = []
    result = ThreeDAgentEvidenceProvider(
        lambda copy: received.append(copy) or response,
    ).validate_configuration(req)
    assert result == response
    assert received[0] == req
    assert received[0] is not req


def test_missing_callable_fails_closed():
    with pytest.raises(ThreeDProviderConfigurationError):
        ThreeDAgentEvidenceProvider().validate_configuration(request())


@pytest.mark.parametrize("response", [
    None,
    "configuration is compatible and ready",
    {"compatible": True, "assembly_valid": True},
])
def test_missing_or_untyped_response_is_rejected(response):
    with pytest.raises(ThreeDProviderResponseError, match="typed ThreeDConfigurationEvidence"):
        ThreeDAgentEvidenceProvider(lambda _request: response).validate_configuration(request())


@pytest.mark.parametrize("changes", [
    {"source": EvidenceSource.DATABASE_AGENT},
    {"request_fingerprint": "different-request"},
    {"configuration_fingerprint": "different-config"},
    {"is_current": False},
    {"is_authoritative": False},
    {"evidence_id": ""},
    {"assembly_valid": None},
    {"assembly_evidence_complete": False},
])
def test_untrusted_stale_mismatched_or_incomplete_evidence_is_rejected(changes):
    req = request()
    if "evidence_id" in changes:
        response = evidence(req).model_copy(update=changes)
    else:
        response = evidence(req, **changes)
    with pytest.raises(ThreeDProviderResponseError):
        ThreeDAgentEvidenceProvider(lambda _request: response).validate_configuration(req)


@pytest.mark.parametrize("components", [
    [],
    [AssemblyComponentEvidence(component_type="stone", component_id="other-id", quantity=2)],
    [AssemblyComponentEvidence(component_type="stone", component_id="stone-mock-1", quantity=1)],
    [AssemblyComponentEvidence(component_type="stone", component_id="stone-mock-1", quantity=3)],
])
def test_validated_assembly_must_match_exact_expected_membership_and_quantity(components):
    req = request()
    response = evidence(req, assembly_components=components)
    with pytest.raises(ThreeDProviderResponseError, match="exact expected"):
        ThreeDAgentEvidenceProvider(lambda _request: response).validate_configuration(req)


def test_invalid_assembly_is_returned_as_structured_failure_evidence():
    req = request()
    response = evidence(
        req,
        compatible=False,
        assembly_valid=False,
        assembly_components=[],
        unsupported_fields=["mock_supported_field"],
    )
    assert ThreeDAgentEvidenceProvider(lambda _request: response).validate_configuration(req) == response


def test_malformed_or_future_dated_evidence_is_rejected():
    req = request()
    malformed = evidence(req).model_copy(update={"compatible": "yes"})
    with pytest.raises(ThreeDProviderResponseError, match="malformed"):
        ThreeDAgentEvidenceProvider(lambda _request: malformed).validate_configuration(req)
    future = evidence(req, observed_at=datetime(2999, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(ThreeDProviderResponseError, match="timestamp"):
        ThreeDAgentEvidenceProvider(lambda _request: future).validate_configuration(req)


def test_request_fingerprint_must_be_derived_from_exact_configuration_and_manifest():
    req = request(configuration_fingerprint="caller-supplied")
    with pytest.raises(ThreeDProviderResponseError, match="request configuration fingerprint"):
        ThreeDAgentEvidenceProvider(lambda _request: pytest.fail("should not call provider"))\
            .validate_configuration(req)


def test_callable_exception_is_sanitized():
    private_detail = "raw private design details"

    def fail(_request):
        raise RuntimeError(private_detail)

    with pytest.raises(ThreeDProviderExecutionError) as raised:
        ThreeDAgentEvidenceProvider(fail).validate_configuration(request())
    assert private_detail not in str(raised.value)

