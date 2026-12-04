"""Approval-boundary and retry routing tests for Validation Agent V2."""

import unittest
import sys
from pathlib import Path

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.validation.catalog import validate_catalog_evidence
from agents.validation.contracts import DatabaseCatalogRequest, DatabaseEvidence
from agents.validation.contracts import CatalogCandidate, DatabaseComponentEvidence
from agents.validation.decision import decide_validation
from agents.validation.orchestrator import ValidationOrchestrator, required_checks_for
from agents.validation.schemas import (
    CheckName,
    CheckResult,
    CheckStatus,
    DecisionRoute,
    EvidenceRecord,
    FULL_DESIGN_REQUIRED_CHECKS,
    InventoryCheckInput,
    RequestedComponent,
    ValidationCase,
    ValidationMode,
    ValidationRequest,
)
from validation_v2_fixtures import OBSERVED, catalog_case, catalog_evidence, decision_request


class DecisionSecurityTests(unittest.TestCase):
    def test_generic_evidence_metadata_cannot_approve(self):
        case = catalog_case()
        generic = EvidenceRecord(
            source="database_agent", evidence_id="generic", request_fingerprint=case.request_fingerprint,
            observed_at=OBSERVED, is_authoritative=True, is_current=True,
        )
        result = CheckResult(check=CheckName.CATALOG, status=CheckStatus.PASSED, evidence=generic)
        decision = decide_validation(decision_request(case, CheckName.CATALOG).model_copy(update={"checks": [result]}))
        self.assertEqual(decision.route, DecisionRoute.INCOMPLETE_VALIDATION)
        self.assertFalse(decision.approved)

    def test_manually_constructed_passed_result_cannot_bypass_evaluator(self):
        case = catalog_case()
        result = CheckResult(check=CheckName.CATALOG, status=CheckStatus.PASSED)
        decision = decide_validation(decision_request(case, CheckName.CATALOG).model_copy(update={"checks": [result]}))
        self.assertEqual(decision.route, DecisionRoute.INCOMPLETE_VALIDATION)

    def test_modified_evaluator_result_invalidates_its_seal(self):
        case = catalog_case()
        evaluated = validate_catalog_evidence(
            DatabaseCatalogRequest(
                request_fingerprint=case.request_fingerprint, items=case.catalog_requests,
            ),
            catalog_evidence(case),
            decision_request(case, CheckName.CATALOG),
        )
        self.assertTrue(evaluated._is_validated())
        modified = evaluated.model_copy(update={"message": "caller changed evaluator result"})
        self.assertFalse(modified._is_validated())
        decision = decide_validation(decision_request(case, CheckName.CATALOG).model_copy(update={"checks": [modified]}))
        self.assertEqual(decision.route, DecisionRoute.INCOMPLETE_VALIDATION)

    def test_nested_evaluator_result_mutation_invalidates_its_seal(self):
        case = catalog_case()
        result = validate_catalog_evidence(
            DatabaseCatalogRequest(request_fingerprint=case.request_fingerprint, items=case.catalog_requests),
            catalog_evidence(case), decision_request(case, CheckName.CATALOG),
        )
        result.catalog_matches.clear()
        self.assertFalse(result._is_validated())
        decision = decide_validation(decision_request(case, CheckName.CATALOG).model_copy(update={"checks": [result]}))
        self.assertEqual(decision.route, DecisionRoute.INCOMPLETE_VALIDATION)

    def test_focused_success_is_not_full_design_approval(self):
        case = catalog_case()
        result = validate_catalog_evidence(
            DatabaseCatalogRequest(request_fingerprint=case.request_fingerprint, items=case.catalog_requests),
            catalog_evidence(case), decision_request(case, CheckName.CATALOG),
        )
        decision = decide_validation(decision_request(case, CheckName.CATALOG).model_copy(update={"checks": [result]}))
        self.assertEqual(decision.route, DecisionRoute.FOCUSED_CHECK_PASSED)
        self.assertFalse(decision.approved)
        self.assertFalse(decision.complete_validation)

    def test_full_design_policy_requires_all_mandatory_checks(self):
        case = ValidationCase(mode=ValidationMode.COMPLETE)
        self.assertEqual(tuple(required_checks_for(case)), FULL_DESIGN_REQUIRED_CHECKS)
        result = ValidationOrchestrator(case).run_all()
        self.assertEqual(result.route, DecisionRoute.INCOMPLETE_VALIDATION)
        self.assertFalse(result.approved)
        self.assertEqual({item.check for item in result.check_results}, set(FULL_DESIGN_REQUIRED_CHECKS))

    def test_unique_exact_catalog_matches_resolve_inventory_ids_and_preserve_quantity(self):
        case = ValidationCase(
            mode=ValidationMode.COMPLETE,
            catalog_requests=[
                {"component_type": "material", "requested_attributes": {"metal": "14K Gold"}},
                {"component_type": "stone", "requested_attributes": {"gem": "ruby", "cut": "round"}},
            ],
            inventory_request=InventoryCheckInput(components=[
                RequestedComponent(component_type="stone", component_id=None, quantity=1),
            ]),
        )

        class Provider:
            def catalog_candidates(self, request):
                return DatabaseEvidence(
                    evidence_id="catalog-exact", request_fingerprint=request.request_fingerprint,
                    observed_at=OBSERVED, is_authoritative=True, is_current=True,
                    operation="catalog", query_status="succeeded", result_complete=True,
                    catalog_candidates=[
                        CatalogCandidate(component_id="MT01", component_type="material", attributes={"metal": "14K Gold"}),
                        CatalogCandidate(component_id="S009", component_type="stone", attributes={"gem": "ruby", "cut": "round"}),
                    ],
                )

            def inventory_snapshot(self, request):
                assert request.material_id == "MT01"
                assert [(item.component_id, item.quantity) for item in request.components] == [("S009", 1)]
                return DatabaseEvidence(
                    evidence_id="inventory-exact", request_fingerprint=request.request_fingerprint,
                    observed_at=OBSERVED, is_authoritative=True, is_current=True,
                    operation="inventory", query_status="succeeded", result_complete=True,
                    components=[
                        DatabaseComponentEvidence(component_id="MT01", component_type="material"),
                        DatabaseComponentEvidence(component_id="S009", component_type="stone", requested_quantity=1, available_quantity=4),
                    ],
                )

        decision = ValidationOrchestrator(case, database_provider=Provider()).run_all()
        by_name = {item.check: item for item in decision.check_results}
        self.assertEqual(by_name[CheckName.CATALOG].status, CheckStatus.PASSED)
        self.assertEqual(by_name[CheckName.INVENTORY].status, CheckStatus.PASSED)
        stone_result = next(item for item in by_name[CheckName.INVENTORY].inventory_components if item.component_type == "stone")
        self.assertEqual(stone_result.component_id, "S009")
        self.assertEqual(stone_result.requested_quantity, 1)
        self.assertEqual(stone_result.available_quantity, 4)
        self.assertFalse(decision.approved)
        self.assertEqual(decision.route, DecisionRoute.INCOMPLETE_VALIDATION)
        self.assertIn("compatibility", decision.summary)
        self.assertIn("price", decision.summary)

    def test_even_handbuilt_full_plan_cannot_pass_with_missing_checks(self):
        request = ValidationRequest(
            request_fingerprint="full", mode=ValidationMode.COMPLETE,
            required_checks=list(FULL_DESIGN_REQUIRED_CHECKS), checks=[],
        )
        decision = decide_validation(request)
        self.assertEqual(decision.route, DecisionRoute.INCOMPLETE_VALIDATION)
        self.assertFalse(decision.approved)

    def test_malformed_stale_mismatched_and_wrong_operation_evidence_do_not_pass(self):
        case = catalog_case()
        with self.assertRaises(ValidationError):
            DatabaseEvidence(
                source="database_agent", evidence_id="bad", request_fingerprint=case.request_fingerprint,
                observed_at=OBSERVED, is_authoritative=True, is_current=True,
                query_status="succeeded", result_complete=True,
            )  # required operation absent

        variants = [
            catalog_evidence(case, is_current=False),
            catalog_evidence(case, request_fingerprint="other-request"),
            catalog_evidence(case, operation="inventory"),
            catalog_evidence(case, query_status="partial"),
        ]
        for evidence in variants:
            with self.subTest(evidence=evidence):
                result = validate_catalog_evidence(
                    DatabaseCatalogRequest(request_fingerprint=case.request_fingerprint, items=case.catalog_requests),
                    evidence, decision_request(case, CheckName.CATALOG),
                )
                decision = decide_validation(decision_request(case, CheckName.CATALOG).model_copy(update={"checks": [result]}))
                self.assertNotEqual(decision.route, DecisionRoute.APPROVED)

    def test_repeated_configuration_and_revision_limit_routes(self):
        case = catalog_case()
        failure = validate_catalog_evidence(
            DatabaseCatalogRequest(request_fingerprint=case.request_fingerprint, items=case.catalog_requests),
            catalog_evidence(case, candidates=[]), decision_request(case, CheckName.CATALOG),
        )
        repeated_request = ValidationRequest(
            request_fingerprint=case.request_fingerprint,
            mode=ValidationMode.FOCUSED,
            required_checks=[CheckName.CATALOG], checks=[failure],
            configuration_fingerprint="same-config",
            last_revision_configuration_fingerprint="same-config",
        )
        self.assertEqual(decide_validation(repeated_request).route, DecisionRoute.RETRY_LIMIT_REACHED)
        limit_request = repeated_request.model_copy(update={
            "configuration_fingerprint": None,
            "last_revision_configuration_fingerprint": None,
            "revision_attempts": 3,
            "max_revision_attempts": 3,
        })
        self.assertEqual(decide_validation(limit_request).route, DecisionRoute.RETRY_LIMIT_REACHED)

    def test_technical_error_is_not_a_design_revision(self):
        case = catalog_case()
        failed_query = validate_catalog_evidence(
            DatabaseCatalogRequest(request_fingerprint=case.request_fingerprint, items=case.catalog_requests),
            catalog_evidence(case, query_status="failed", result_complete=False),
            decision_request(case, CheckName.CATALOG),
        )
        decision = decide_validation(decision_request(case, CheckName.CATALOG).model_copy(update={"checks": [failed_query]}))
        self.assertEqual(decision.route, DecisionRoute.TECHNICAL_ERROR)
        self.assertFalse(decision.revision_feedback)

    def test_evaluator_seal_is_not_source_authentication(self):
        """A correctly shaped provider result can seal; trusted provider wiring remains essential."""
        case = catalog_case()
        fabricated_but_well_formed = catalog_evidence(case)
        evaluated = validate_catalog_evidence(
            DatabaseCatalogRequest(request_fingerprint=case.request_fingerprint, items=case.catalog_requests),
            fabricated_but_well_formed,
            decision_request(case, CheckName.CATALOG),
        )
        self.assertTrue(evaluated._is_validated())
        decision = decide_validation(
            decision_request(case, CheckName.CATALOG).model_copy(update={"checks": [evaluated]})
        )
        self.assertEqual(decision.route, DecisionRoute.FOCUSED_CHECK_PASSED)
        # The seal proves evaluator execution and result integrity only; it does
        # not cryptographically authenticate an evidence source.
        self.assertTrue(evaluated.evidence.is_authoritative)

    def test_request_fingerprints_are_derived_and_content_bound(self):
        first = catalog_case()
        same = catalog_case(attrs={"gem": "sapphire"})
        changed = catalog_case(attrs={"gem": "ruby"})
        self.assertEqual(first.request_fingerprint, same.request_fingerprint)
        self.assertNotEqual(first.request_fingerprint, changed.request_fingerprint)
        with self.assertRaises(ValidationError):
            ValidationCase(mode=ValidationMode.COMPLETE, request_fingerprint="caller-chosen")


if __name__ == "__main__":
    unittest.main()
