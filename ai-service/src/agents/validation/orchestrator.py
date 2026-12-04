"""Trusted check planning and unified deterministic validation orchestration."""

from __future__ import annotations

import time
from threading import RLock
from typing import Any

from pydantic import ValidationError

from ..shared.logging import logger, request_log_id
from .adaptation import evaluate_adaptation
from .catalog import validate_catalog_evidence
from .configuration import evaluate_configuration_evidence
from .contracts import (
    DatabaseCatalogRequest,
    DatabaseEvidence,
    DatabaseInventoryRequest,
    PricingEvidence,
    PricingRequest,
    ThreeDConfigurationEvidence,
    ThreeDConfigurationRequest,
)
from .decision import decide_validation
from .inventory import make_database_inventory_request, validate_inventory_evidence
from .pricing import validate_price_evidence
from .providers import DatabaseEvidenceProvider, PricingEvidenceProvider, ThreeDEvidenceProvider
from .schemas import (
    CheckName,
    CheckResult,
    CheckStatus,
    FULL_DESIGN_REQUIRED_CHECKS,
    InventoryCheckInput,
    RequestedComponent,
    ValidationCase,
    ValidationDecision,
    ValidationMode,
    ValidationRequest,
)


def required_checks_for(case: ValidationCase) -> list[CheckName]:
    """Determine required checks from trusted app-supplied case data, never LLM tool choice."""
    if case.mode == ValidationMode.COMPLETE:
        # Fixed full-design policy: absent inputs/evidence remain incomplete.
        return list(FULL_DESIGN_REQUIRED_CHECKS)
    checks: list[CheckName] = []
    if case.catalog_requests:
        checks.append(CheckName.CATALOG)
    if case.inventory_request is not None:
        checks.append(CheckName.INVENTORY)
    if case.pricing_request is not None:
        checks.append(CheckName.PRICE)
    if case.three_d_configuration is not None:
        checks.append(CheckName.COMPATIBILITY)
        checks.append(CheckName.ADAPTATION)
    return checks


def _missing_check(check: CheckName, message: str) -> CheckResult:
    return CheckResult(check=check, status=CheckStatus.SKIPPED, message=message)


class ValidationOrchestrator:
    """Run only app-required checks using explicitly injected evidence providers."""

    def __init__(
        self,
        case: ValidationCase,
        *,
        database_provider: DatabaseEvidenceProvider | None = None,
        pricing_provider: PricingEvidenceProvider | None = None,
        three_d_provider: ThreeDEvidenceProvider | None = None,
    ) -> None:
        # Snapshot nested mutable mappings so inputs cannot change while tools run.
        self.case = case.model_copy(deep=True)
        self.database_provider = database_provider
        self.pricing_provider = pricing_provider
        self.three_d_provider = three_d_provider
        self.required_checks = required_checks_for(self.case)
        self.decision_request = ValidationRequest(
            request_fingerprint=self.case.request_fingerprint,
            mode=self.case.mode,
            required_checks=self.required_checks,
            checks=[],
            revision_attempts=self.case.revision_attempts,
            max_revision_attempts=self.case.max_revision_attempts,
            configuration_fingerprint=self.case.configuration_fingerprint,
            last_revision_configuration_fingerprint=self.case.last_revision_configuration_fingerprint,
        )
        self._results: dict[CheckName, CheckResult] = {}
        self._catalog_requests = [dict(item) for item in self.case.catalog_requests]
        # ReAct may ask LangGraph to execute independent-looking check tools in
        # parallel. Serialize per-request check evaluation so Inventory can
        # consume the Catalog result and each provider is called at most once.
        self._check_lock = RLock()

    def _inventory_with_exact_catalog_ids(self, inventory: InventoryCheckInput) -> InventoryCheckInput:
        """Resolve only a unique exact catalog match; preserve every requested quantity."""
        catalog = self._results.get(CheckName.CATALOG)
        if catalog is None and CheckName.CATALOG in self.required_checks:
            catalog = self.check(CheckName.CATALOG)
        if catalog is None:
            return inventory

        request_counts: dict[str, int] = {}
        for item in self._catalog_requests:
            kind = item.get("component_type")
            if isinstance(kind, str):
                request_counts[kind] = request_counts.get(kind, 0) + 1
        matches_by_type: dict[str, list[Any]] = {}
        for match in catalog.catalog_matches:
            matches_by_type.setdefault(match.component_type, []).append(match)

        resolved_ids: dict[str, str] = {}
        for kind, matches in matches_by_type.items():
            if request_counts.get(kind) != 1 or len(matches) != 1:
                continue
            match = matches[0]
            if match.status == "matched" and match.selected_component_id:
                resolved_ids[kind] = match.selected_component_id

        components = [
            item.model_copy(update={"component_id": resolved_ids.get(item.component_type)})
            if item.component_id is None else item
            for item in inventory.components
        ]
        material_id = inventory.material_id or resolved_ids.get("material")
        return InventoryCheckInput(material_id=material_id, components=components)

    def _run_adaptation(self) -> CheckResult:
        result = evaluate_adaptation(self.case, self.decision_request)
        if result.status == CheckStatus.PASSED and result.adaptation_result is not None:
            self._catalog_requests = [dict(item) for item in result.adaptation_result.catalog_requests]
        return result

    def _provider_call(self, tool_name: str, provider: Any, method_name: str, request: Any) -> Any:
        started = time.perf_counter()
        logger.info(
            "event=validation.provider.started request=%s agent=validation tool=%s",
            request_log_id.get(), tool_name,
        )
        try:
            method = getattr(provider, method_name)
            # Keep the canonical request immutable from the validator's view.
            result = method(request.model_copy(deep=True))
        except Exception as exc:
            logger.warning(
                "event=validation.provider.failed request=%s agent=validation tool=%s status=failed elapsed_ms=%.1f error_type=%s",
                request_log_id.get(), tool_name, (time.perf_counter() - started) * 1000,
                type(exc).__name__,
            )
            raise
        logger.info(
            "event=validation.provider.completed request=%s agent=validation tool=%s status=%s elapsed_ms=%.1f result_type=%s",
            request_log_id.get(), tool_name, "completed", (time.perf_counter() - started) * 1000,
            type(result).__name__,
        )
        return result

    @staticmethod
    def _technical(check: CheckName, message: str) -> CheckResult:
        return CheckResult(check=check, status=CheckStatus.TECHNICAL_ERROR, message=message)

    def _run_catalog(self) -> CheckResult:
        # Adaptation is deterministic and precedes any catalog lookup, regardless
        # of which tool the model selected first.
        if CheckName.ADAPTATION in self.required_checks:
            self.check(CheckName.ADAPTATION)
        if not self._catalog_requests:
            return _missing_check(CheckName.CATALOG, "No trusted catalog request was supplied.")
        try:
            request = DatabaseCatalogRequest(
                request_fingerprint=self.case.request_fingerprint,
                items=self._catalog_requests,
            )
        except (ValidationError, TypeError, ValueError):
            return self._technical(CheckName.CATALOG, "The trusted catalog request did not match its typed contract.")
        if self.database_provider is None:
            return self._technical(CheckName.CATALOG, "The approved Database Agent evidence provider is unavailable.")
        try:
            evidence = self._provider_call(
                "database_catalog_evidence", self.database_provider, "catalog_candidates", request,
            )
        except Exception:
            return self._technical(CheckName.CATALOG, "The catalog evidence provider failed.")
        if evidence is not None and not isinstance(evidence, DatabaseEvidence):
            return self._technical(CheckName.CATALOG, "The catalog provider returned an unsupported evidence type.")
        return validate_catalog_evidence(request, evidence, self.decision_request)

    def _run_inventory(self) -> CheckResult:
        if self.case.inventory_request is None:
            return _missing_check(CheckName.INVENTORY, "No trusted inventory request was supplied.")
        inventory = self._inventory_with_exact_catalog_ids(self.case.inventory_request)
        db_request, _aggregated, issues = make_database_inventory_request(
            self.case.request_fingerprint, inventory,
        )
        if issues:
            # The deterministic validator returns customer clarification without
            # assuming a component ID or quantity.
            return validate_inventory_evidence(inventory, None, self.decision_request)
        if self.database_provider is None:
            return self._technical(CheckName.INVENTORY, "The approved Database Agent evidence provider is unavailable.")
        try:
            evidence = self._provider_call(
                "database_inventory_evidence", self.database_provider, "inventory_snapshot", db_request,
            )
        except Exception:
            return self._technical(CheckName.INVENTORY, "The inventory evidence provider failed.")
        if evidence is not None and not isinstance(evidence, DatabaseEvidence):
            return self._technical(CheckName.INVENTORY, "The inventory provider returned an unsupported evidence type.")
        return validate_inventory_evidence(inventory, evidence, self.decision_request)

    def _run_price(self) -> CheckResult:
        if self.case.pricing_request is None:
            return _missing_check(CheckName.PRICE, "No trusted pricing request was supplied.")
        pricing_payload = dict(self.case.pricing_request)
        design_fingerprint = self.case.design_fingerprint
        if not design_fingerprint:
            return CheckResult(
                check=CheckName.PRICE,
                status=CheckStatus.SKIPPED,
                message="A current design fingerprint is required for pricing evidence.",
            )
        allowed = {"design", "budget", "budget_currency"}
        if set(pricing_payload) - allowed:
            return self._technical(CheckName.PRICE, "The trusted pricing request contains unsupported fields.")
        try:
            request = PricingRequest(
                request_fingerprint=self.case.request_fingerprint,
                design_fingerprint=design_fingerprint,
                **pricing_payload,
            )
        except (ValidationError, TypeError, ValueError):
            return self._technical(CheckName.PRICE, "The trusted pricing request did not match its typed contract.")
        if self.pricing_provider is None:
            return self._technical(CheckName.PRICE, "The approved pricing provider is unavailable.")
        try:
            evidence = self._provider_call(
                "approved_price_preview", self.pricing_provider, "preview_price", request,
            )
        except Exception:
            return self._technical(CheckName.PRICE, "The pricing provider failed.")
        if evidence is not None and not isinstance(evidence, PricingEvidence):
            return self._technical(CheckName.PRICE, "The pricing provider returned an unsupported evidence type.")
        return validate_price_evidence(request, evidence, self.decision_request)

    def _run_compatibility(self) -> CheckResult:
        if self.case.three_d_configuration is None:
            return _missing_check(CheckName.COMPATIBILITY, "No trusted 3D configuration was supplied.")
        configuration_fingerprint = self.case.configuration_fingerprint
        if configuration_fingerprint is None:
            return _missing_check(CheckName.COMPATIBILITY, "No canonical configuration was supplied.")
        request = ThreeDConfigurationRequest(
            request_fingerprint=self.case.request_fingerprint,
            configuration_fingerprint=configuration_fingerprint,
            configuration=self.case.three_d_configuration,
            expected_assembly_components=self.case.expected_assembly_components,
        )
        if self.three_d_provider is None:
            return self._technical(CheckName.COMPATIBILITY, "The 3D Configuration Agent evidence provider is unavailable.")
        try:
            evidence = self._provider_call(
                "three_d_configuration_evidence", self.three_d_provider,
                "validate_configuration", request,
            )
        except Exception:
            return self._technical(CheckName.COMPATIBILITY, "The 3D evidence provider failed.")
        if evidence is not None and not isinstance(evidence, ThreeDConfigurationEvidence):
            return self._technical(CheckName.COMPATIBILITY, "The 3D provider returned an unsupported evidence type.")
        return evaluate_configuration_evidence(request, evidence, self.decision_request)

    def check(self, name: CheckName) -> CheckResult:
        """Run an applicable operation once; model tool choices do not set scope."""
        with self._check_lock:
            if name in self._results:
                return self._results[name]
            if name not in self.required_checks:
                result = _missing_check(name, "This check was not required by the trusted application plan.")
            elif name == CheckName.CATALOG:
                result = self._run_catalog()
            elif name == CheckName.INVENTORY:
                result = self._run_inventory()
            elif name == CheckName.PRICE:
                result = self._run_price()
            elif name == CheckName.COMPATIBILITY:
                result = self._run_compatibility()
            elif name == CheckName.ADAPTATION:
                result = self._run_adaptation()
            else:
                result = _missing_check(name, "No provider interface is registered for this check.")
            self._results[name] = result
            return result

    def run_all_results(self) -> list[CheckResult]:
        """Execute every trusted required check, independent of model tool choice."""
        return [self.check(name) for name in self.required_checks]

    def run_all(self) -> ValidationDecision:
        """Run every application-required check even if ReAct did not select it."""
        checks = self.run_all_results()
        request = self.decision_request.model_copy(update={"checks": checks})
        return decide_validation(request)

    def finalize_after_react_failure(self) -> ValidationDecision:
        """Decide from cached evidence without starting checks after model failure.

        Results already produced by typed tools are retained. Every required
        check that did not finish is marked technical-error, so an interrupted
        ReAct turn cannot imply that missing evidence passed.
        """
        with self._check_lock:
            required = self.required_checks or [CheckName.CATALOG]
            checks = [
                self._results.get(name) or CheckResult(
                    check=name,
                    status=CheckStatus.TECHNICAL_ERROR,
                    message="The Validation Agent stopped before this required check produced evidence.",
                )
                for name in required
            ]
            request = self.decision_request.model_copy(update={
                "required_checks": required,
                "checks": checks,
            })
            return decide_validation(request)


def orchestrate_validation(
    case: ValidationCase,
    *,
    database_provider: DatabaseEvidenceProvider | None = None,
    pricing_provider: PricingEvidenceProvider | None = None,
    three_d_provider: ThreeDEvidenceProvider | None = None,
) -> ValidationDecision:
    """Public deterministic entry point, independent of the language model."""
    return ValidationOrchestrator(
        case,
        database_provider=database_provider,
        pricing_provider=pricing_provider,
        three_d_provider=three_d_provider,
    ).run_all()
