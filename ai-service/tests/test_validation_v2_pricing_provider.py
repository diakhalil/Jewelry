"""Offline HTTP contract tests for the optional pricing evidence provider."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.validation.contracts import PricingRequest  # noqa: E402
from agents.validation.decision import decide_validation  # noqa: E402
from agents.validation.fingerprints import fingerprint_payload  # noqa: E402
from agents.validation.pricing import validate_price_evidence  # noqa: E402
from agents.validation.pricing_provider import (  # noqa: E402
    BackendPricingEvidenceProvider,
    PricingProviderConfigurationError,
    PricingProviderRequestError,
    PricingProviderResponseError,
)
from agents.validation.schemas import CheckName, ValidationMode, ValidationRequest  # noqa: E402


class MockResponse:
    def __init__(self, payload, *, status=200):
        self.payload = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, limit):
        return self.payload[:limit]


def _request(**overrides):
    design = {"test_design": "confirmed"}
    values = dict(
        request_fingerprint="r" * 64,
        design_fingerprint=fingerprint_payload({"design": design}),
        design=design,
        budget=25,
        budget_currency="CUR",
    )
    values.update(overrides)
    return PricingRequest(**values)


def _payload(request=None, **overrides):
    data = {"computedPrice": 12.5, "breakdown": {"mock": True}, "currency": "CUR"}
    if request is not None:
        data["requestFingerprint"] = request.request_fingerprint
        data["designFingerprint"] = request.design_fingerprint
    data.update(overrides)
    return data


def test_client_binds_valid_response_to_request_and_uses_bounded_timeout():
    request = _request()
    captured = {}

    def opener(http_request, *, timeout):
        captured["request"] = http_request
        captured["timeout"] = timeout
        return MockResponse(_payload(request))

    evidence = BackendPricingEvidenceProvider(
        "https://approved.example.invalid/api/accessory-instance/preview",
        timeout=3.5,
        currency_verifier=lambda value: value == "CUR",
        opener=opener,
    ).preview_price(request)

    assert evidence.request_fingerprint == request.request_fingerprint
    assert evidence.design_fingerprint == request.design_fingerprint
    assert evidence.computed_total == 12.5
    assert evidence.currency == "CUR"
    assert evidence.budget == 25
    assert captured["timeout"] == 3.5
    assert captured["request"].get_header("X-request-fingerprint") == request.request_fingerprint
    assert json.loads(captured["request"].data) == request.design


def test_missing_endpoint_fails_closed_without_http_call():
    def forbidden(*_args, **_kwargs):
        raise AssertionError("no endpoint means no request")

    with pytest.raises(PricingProviderConfigurationError):
        BackendPricingEvidenceProvider(endpoint="", opener=forbidden).preview_price(_request())


def test_timeout_is_capped():
    with pytest.raises(ValueError, match="10 seconds"):
        BackendPricingEvidenceProvider("https://approved.example.invalid/preview", timeout=10.1)


def test_design_fingerprint_mismatch_stops_before_http_call():
    request = _request(design_fingerprint="x" * 64)
    with pytest.raises(PricingProviderRequestError, match="fingerprint"):
        BackendPricingEvidenceProvider(
            "https://approved.example.invalid/preview",
            opener=lambda *_args, **_kwargs: pytest.fail("should not issue request"),
        ).preview_price(request)


@pytest.mark.parametrize("payload", [
    {"computedPrice": 12.5, "breakdown": {}},  # legacy endpoint has no currency
    {"computedPrice": 12.5, "breakdown": {}, "currency": "  "},
    {"computedPrice": True, "breakdown": {}, "currency": "CUR"},
    {"computedPrice": -1, "breakdown": {}, "currency": "CUR"},
    {"computedPrice": float("inf"), "breakdown": {}, "currency": "CUR"},
    {"computedPrice": 12.5, "breakdown": [], "currency": "CUR"},
])
def test_invalid_response_never_creates_evidence(payload):
    with pytest.raises(PricingProviderResponseError):
        BackendPricingEvidenceProvider(
            "https://approved.example.invalid/preview",
            opener=lambda *_args, **_kwargs: MockResponse(payload),
        ).preview_price(_request())


@pytest.mark.parametrize("key", ["requestFingerprint", "designFingerprint"])
def test_mismatched_echoed_fingerprint_is_rejected(key):
    request = _request()
    response = _payload(request, **{key: "mismatch"})
    with pytest.raises(PricingProviderResponseError, match="fingerprint"):
        BackendPricingEvidenceProvider(
            "https://approved.example.invalid/preview",
            opener=lambda *_args, **_kwargs: MockResponse(response),
        ).preview_price(request)


def test_http_failure_exposes_no_response_body_or_backend_detail():
    secret_detail = "raw backend detail must not escape"

    def opener(*_args, **_kwargs):
        raise URLError(secret_detail)

    with pytest.raises(PricingProviderRequestError) as raised:
        BackendPricingEvidenceProvider(
            "https://approved.example.invalid/preview", opener=opener,
        ).preview_price(_request())
    assert secret_detail not in str(raised.value)


def test_currency_mismatch_is_preserved_for_deterministic_clarification():
    request = _request(budget_currency="BUDGET")
    evidence = BackendPricingEvidenceProvider(
        "https://approved.example.invalid/preview",
        currency_verifier=lambda _value: True,
        opener=lambda *_args, **_kwargs: MockResponse(_payload(request, currency="QUOTE")),
    ).preview_price(request)
    decision_request = ValidationRequest(
        request_fingerprint=request.request_fingerprint,
        mode=ValidationMode.FOCUSED,
        required_checks=[CheckName.PRICE],
    )
    result = validate_price_evidence(request, evidence, decision_request)
    assert result.status.value == "clarification_required"
    decision = decide_validation(decision_request.model_copy(update={"checks": [result]}))
    assert decision.approved is False


def test_defined_currency_is_not_accepted_without_approved_verifier():
    request = _request()
    with pytest.raises(PricingProviderConfigurationError, match="currency verification"):
        BackendPricingEvidenceProvider(
            "https://approved.example.invalid/preview",
            opener=lambda *_args, **_kwargs: MockResponse(_payload(request)),
        ).preview_price(request)

