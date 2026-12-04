"""Bounded HTTP adapter for an explicitly configured read-only price preview.

This client does not calculate prices. Its endpoint must be supplied by
server-owned configuration; it has no default URL. Only bounded, validated
price evidence is returned. The legacy preview response lacks currency, so that
response is deliberately rejected until the approved service supplies it.
"""

from __future__ import annotations

import json
import math
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from pydantic import ValidationError

from .contracts import PricingEvidence, PricingRequest
from .fingerprints import fingerprint_payload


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
