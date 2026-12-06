"""Focused deterministic Validation Agent checks using evidence fixtures only."""

import unittest
import sys
from pathlib import Path

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.validation.catalog import validate_catalog_evidence
from agents.validation.configuration import evaluate_configuration_evidence
from agents.validation.contracts import (
    AssemblyComponentEvidence,
    CatalogCandidate,
    ComponentReference,
    DatabaseCatalogRequest,
    DatabaseEvidence,
    PricingRequest,
    ThreeDConfigurationRequest,
)
from agents.validation.inventory import validate_inventory_evidence
from agents.validation.pricing import validate_price_evidence
from agents.validation.schemas import CheckName, CheckStatus, DecisionRoute, ExpectedAssemblyComponent
from validation_v2_fixtures import (
    catalog_case,
    catalog_evidence,
    configuration_case,
    configuration_evidence,
    decision_request,
    inventory_case,
    inventory_evidence,
    price_case,
    pricing_evidence,
)


class CatalogValidationTests(unittest.TestCase):
    def evaluate(self, case, evidence):
        request = DatabaseCatalogRequest(
            request_fingerprint=case.request_fingerprint,
            items=case.catalog_requests,
        )
        return validate_catalog_evidence(request, evidence, decision_request(case, CheckName.CATALOG))

    def test_exact_component_match(self):
        result = self.evaluate(catalog_case(), catalog_evidence(catalog_case()))
        self.assertEqual(result.status, CheckStatus.PASSED)
        self.assertEqual(result.catalog_matches[0].selected_component_id, "S-1")
        self.assertTrue(result._is_validated())

    def test_ambiguous_exact_matches_require_clarification(self):
        case = catalog_case()
        evidence = catalog_evidence(case, candidates=[
            CatalogCandidate(component_id="S-1", component_type="stone", attributes={"gem": "sapphire"}),
            CatalogCandidate(component_id="S-2", component_type="stone", attributes={"gem": "sapphire"}),
        ])
        result = self.evaluate(case, evidence)
        self.assertEqual(result.status, CheckStatus.CLARIFICATION_REQUIRED)
        self.assertIsNotNone(result.clarification)
        self.assertTrue(result._is_validated())  # it seals evaluated evidence, not an approval

    def test_unavailable_component_is_a_supported_failed_check(self):
        case = catalog_case()
        result = self.evaluate(case, catalog_evidence(case, candidates=[]))
        self.assertEqual(result.status, CheckStatus.FAILED)
        self.assertTrue(result._is_validated())

    def test_failed_database_query_is_technical_not_unavailable(self):
        case = catalog_case()
        result = self.evaluate(case, catalog_evidence(case, query_status="failed", result_complete=False))
        self.assertEqual(result.status, CheckStatus.TECHNICAL_ERROR)
        self.assertEqual(result.catalog_matches, [])

    def test_incomplete_catalog_evidence_cannot_pass(self):
        case = catalog_case()
        result = self.evaluate(case, catalog_evidence(case, result_complete=False))
        self.assertEqual(result.status, CheckStatus.SKIPPED)
        self.assertFalse(result._is_validated())

    def test_duplicate_candidate_ids_invalidate_evidence(self):
        case = catalog_case()
        candidate = CatalogCandidate(component_id="S-1", component_type="stone", attributes={"gem": "sapphire"})
        result = self.evaluate(case, catalog_evidence(case, candidates=[candidate, candidate]))
        self.assertEqual(result.status, CheckStatus.SKIPPED)


class InventoryValidationTests(unittest.TestCase):
    def test_sufficient_stock(self):
        case = inventory_case()
        result = validate_inventory_evidence(case.inventory_request, inventory_evidence(case),
                                             decision_request(case, CheckName.INVENTORY))
        self.assertEqual(result.status, CheckStatus.PASSED)
        self.assertEqual(result.inventory_components[0].available_quantity, 4)

    def test_insufficient_stock_is_a_revision_failure(self):
        case = inventory_case()
        result = validate_inventory_evidence(case.inventory_request,
                                             inventory_evidence(case, available=1),
                                             decision_request(case, CheckName.INVENTORY))
        self.assertEqual(result.status, CheckStatus.FAILED)
        self.assertTrue(result._is_validated())

    def test_repeated_component_ids_aggregate_requested_quantity(self):
        from agents.validation.schemas import InventoryCheckInput, RequestedComponent

        case = inventory_case(components=[
            RequestedComponent(component_type="stone", component_id="S-1", quantity=1),
            RequestedComponent(component_type="stone", component_id="S-1", quantity=2),
        ])
        evidence = inventory_evidence(case, available=3, request_quantity=3)
        result = validate_inventory_evidence(case.inventory_request, evidence,
                                             decision_request(case, CheckName.INVENTORY))
        self.assertEqual(result.status, CheckStatus.PASSED)
        self.assertEqual(result.inventory_components[0].requested_quantity, 3)

    def test_missing_component_classification_is_incomplete_not_unavailable(self):
        case = inventory_case()
        evidence = inventory_evidence(case, rows=[])
        result = validate_inventory_evidence(case.inventory_request, evidence,
                                             decision_request(case, CheckName.INVENTORY))
        self.assertEqual(result.status, CheckStatus.SKIPPED)

    def test_explicit_unavailable_component_requires_revision(self):
        case = inventory_case()
        evidence = inventory_evidence(case, rows=[], unavailable=[
            ComponentReference(component_type="stone", component_id="S-1")
        ])
        result = validate_inventory_evidence(case.inventory_request, evidence,
                                             decision_request(case, CheckName.INVENTORY))
        self.assertEqual(result.status, CheckStatus.FAILED)
        self.assertIn("unavailable", result.message)

    def test_unresolved_component_cannot_be_called_unavailable(self):
        case = inventory_case()
        evidence = inventory_evidence(case, rows=[], unresolved=[
            ComponentReference(component_type="stone", component_id="S-1")
        ])
        result = validate_inventory_evidence(case.inventory_request, evidence,
                                             decision_request(case, CheckName.INVENTORY))
        self.assertEqual(result.status, CheckStatus.SKIPPED)

    def test_failed_inventory_query_is_technical(self):
        case = inventory_case()
        evidence = inventory_evidence(case, rows=[], query_status="failed", result_complete=False,
                                     unavailable=[ComponentReference(component_type="stone", component_id="S-1")])
        result = validate_inventory_evidence(case.inventory_request, evidence,
                                             decision_request(case, CheckName.INVENTORY))
        self.assertEqual(result.status, CheckStatus.TECHNICAL_ERROR)

    def test_missing_and_invalid_quantities_are_not_defaulted(self):
        from agents.validation.schemas import InventoryCheckInput, RequestedComponent

        case = inventory_case(components=[
            RequestedComponent(component_type="stone", component_id="S-1", quantity=None)
        ])
        result = validate_inventory_evidence(case.inventory_request, None,
                                             decision_request(case, CheckName.INVENTORY))
        self.assertEqual(result.status, CheckStatus.CLARIFICATION_REQUIRED)
        with self.assertRaises(ValidationError):
            RequestedComponent(component_type="stone", component_id="S-1", quantity=0)
        with self.assertRaises(ValidationError):
            RequestedComponent(component_type="stone", component_id="S-1", quantity=True)


class PricingValidationTests(unittest.TestCase):
    def evaluate(self, case, total, currency="USD"):
        from agents.validation.contracts import PricingEvidence

        request = PricingRequest(
            request_fingerprint=case.request_fingerprint,
            design_fingerprint=case.design_fingerprint,
            **case.pricing_request,
        )
        evidence = pricing_evidence(case, total=total, currency=currency)
        return validate_price_evidence(request, evidence, decision_request(case, CheckName.PRICE))

    def test_within_budget_and_exact_budget(self):
        case = price_case(budget=100)
        self.assertEqual(self.evaluate(case, 80).status, CheckStatus.PASSED)
        self.assertEqual(self.evaluate(case, 100).status, CheckStatus.PASSED)

    def test_over_budget_is_a_revision_failure(self):
        case = price_case(budget=100)
        result = self.evaluate(case, 100.01)
        self.assertEqual(result.status, CheckStatus.FAILED)
        self.assertTrue(result._is_validated())

    def test_missing_or_mismatched_currency_requires_clarification(self):
        case = price_case(budget_currency="USD")
        self.assertEqual(self.evaluate(case, 50, currency=None).status, CheckStatus.CLARIFICATION_REQUIRED)
        self.assertEqual(self.evaluate(case, 50, currency="EUR").status, CheckStatus.CLARIFICATION_REQUIRED)

    def test_non_finite_or_boolean_price_is_rejected(self):
        case = price_case()
        with self.assertRaises(ValidationError):
            pricing_evidence(case, total=float("nan"))
        with self.assertRaises(ValidationError):
            pricing_evidence(case, total=float("inf"))
        with self.assertRaises(ValidationError):
            pricing_evidence(case, total=True)


class ThreeDValidationTests(unittest.TestCase):
    def evaluate(self, case, evidence):
        request = ThreeDConfigurationRequest(
            request_fingerprint=case.request_fingerprint,
            configuration_fingerprint=case.configuration_fingerprint,
            configuration=case.three_d_configuration,
            expected_assembly_components=case.expected_assembly_components,
        )
        return evaluate_configuration_evidence(request, evidence,
                                               decision_request(case, CheckName.COMPATIBILITY))

    def test_compatible_configuration_with_complete_exact_assembly_passes(self):
        case = configuration_case()
        result = self.evaluate(case, configuration_evidence(case))
        self.assertEqual(result.status, CheckStatus.PASSED)

    def test_unsupported_configuration_is_revision_failure(self):
        case = configuration_case()
        result = self.evaluate(case, configuration_evidence(case, compatible=False,
                                                            unsupported_fields=["setting"]))
        self.assertEqual(result.status, CheckStatus.FAILED)

    def test_incomplete_assembly_evidence_is_not_a_failure_or_pass(self):
        case = configuration_case()
        result = self.evaluate(case, configuration_evidence(case, assembly_evidence_complete=False))
        self.assertEqual(result.status, CheckStatus.SKIPPED)

    def test_missing_component_and_wrong_quantity_are_incomplete(self):
        case = configuration_case()
        missing = self.evaluate(case, configuration_evidence(case, components=[]))
        wrong_quantity = self.evaluate(case, configuration_evidence(case, components=[
            AssemblyComponentEvidence(component_type="stone", component_id="S-1", quantity=2)
        ]))
        self.assertEqual(missing.status, CheckStatus.SKIPPED)
        self.assertEqual(wrong_quantity.status, CheckStatus.SKIPPED)

    def test_mismatched_configuration_fingerprint_is_incomplete(self):
        case = configuration_case()
        result = self.evaluate(case, configuration_evidence(case, configuration_fingerprint="stale"))
        self.assertEqual(result.status, CheckStatus.SKIPPED)


if __name__ == "__main__":
    unittest.main()
