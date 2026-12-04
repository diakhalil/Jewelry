"""Shared ReAct Agent tests with a local scripted LangChain chat model."""

import unittest
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.shared.state import AgentState
from agents.validation.agent import ValidationAgent
from agents.validation.schemas import DecisionRoute, ValidationMode
from validation_v2_fixtures import catalog_case, catalog_evidence


class ScriptedToolModel(BaseChatModel):
    """Fake model returns one scripted tool call, then a final response."""

    selection: str
    calls: int = 0
    available_tool_names: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "validation-test-model"

    def bind_tools(self, tools, **kwargs):
        self.available_tool_names = [tool.name for tool in tools]
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        if self.calls == 1 and self.selection != "none":
            message = AIMessage(content="", tool_calls=[{
                "name": self.selection,
                "args": {},
                "id": f"call-{self.calls}",
            }])
        else:
            message = AIMessage(content="APPROVED: every part of this design passed.")
        return ChatResult(generations=[ChatGeneration(message=message)])


class RateLimitedModel(BaseChatModel):
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "validation-rate-limit-test-model"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        raise RuntimeError("429 RESOURCE_EXHAUSTED")


class ToolThenFailModel(BaseChatModel):
    selected_tools: list[str]
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "validation-tool-then-fail-test-model"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return ChatResult(generations=[ChatGeneration(message=AIMessage(
                content="",
                tool_calls=[{
                    "name": name, "args": {}, "id": f"validation-call-{index}",
                } for index, name in enumerate(self.selected_tools)],
            ))])
        raise RuntimeError("429 RESOURCE_EXHAUSTED")


class MockDatabaseProvider:
    def __init__(self, evidence):
        self.evidence = evidence
        self.catalog_calls = 0

    def catalog_candidates(self, request):
        self.catalog_calls += 1
        self.last_request = request
        return self.evidence

    def inventory_snapshot(self, request):
        raise AssertionError("focused catalog request must not call inventory")


class CatalogInventoryProvider:
    def __init__(self):
        self.catalog_calls = 0
        self.inventory_calls = 0

    def catalog_candidates(self, request):
        from agents.validation.contracts import CatalogCandidate, DatabaseEvidence
        self.catalog_calls += 1
        return DatabaseEvidence(
            evidence_id="agent-catalog-evidence",
            request_fingerprint=request.request_fingerprint,
            observed_at=datetime.now(timezone.utc),
            is_authoritative=True, is_current=True,
            operation="catalog", query_status="succeeded", result_complete=True,
            catalog_candidates=[CatalogCandidate(
                component_id="synthetic-sapphire", component_type="stone",
                attributes={"gem": "sapphire"},
            )],
        )

    def inventory_snapshot(self, request):
        from agents.validation.contracts import DatabaseComponentEvidence, DatabaseEvidence
        self.inventory_calls += 1
        component = request.components[0]
        return DatabaseEvidence(
            evidence_id="agent-inventory-evidence",
            request_fingerprint=request.request_fingerprint,
            observed_at=datetime.now(timezone.utc),
            is_authoritative=True, is_current=True,
            operation="inventory", query_status="succeeded", result_complete=True,
            components=[DatabaseComponentEvidence(
                component_id=component.component_id,
                component_type=component.component_type,
                requested_quantity=component.quantity,
                available_quantity=4,
            )],
        )


class ValidationAgentReActTests(unittest.TestCase):
    def run_case(self, selection):
        case = catalog_case()
        provider = MockDatabaseProvider(catalog_evidence(case))
        model = ScriptedToolModel(selection=selection)
        agent = ValidationAgent(model, database_provider=provider)
        output = agent.invoke(AgentState(question="Check my confirmed sapphire selection."), case)
        return output, model, provider

    def test_model_selects_individual_check_tool(self):
        output, model, provider = self.run_case("validate_catalog")
        self.assertEqual(output.decision.route, DecisionRoute.FOCUSED_CHECK_PASSED)
        self.assertFalse(output.decision.approved)
        self.assertEqual(provider.catalog_calls, 1)
        self.assertIn("run_unified_validation", model.available_tool_names)

    def test_model_selects_unified_validation_tool(self):
        output, model, provider = self.run_case("run_unified_validation")
        self.assertEqual(output.decision.route, DecisionRoute.FOCUSED_CHECK_PASSED)
        self.assertEqual(provider.catalog_calls, 1)
        self.assertEqual(model.calls, 1)

    def test_model_selects_no_tools_but_required_work_still_runs(self):
        output, model, provider = self.run_case("none")
        self.assertEqual(output.decision.route, DecisionRoute.FOCUSED_CHECK_PASSED)
        self.assertEqual(provider.catalog_calls, 1)
        self.assertEqual(model.calls, 1)

    def test_model_output_cannot_override_deterministic_result(self):
        # The fake's natural-language final response is ignored for routing.
        output, _model, _provider = self.run_case("none")
        self.assertNotEqual(output.decision.route, DecisionRoute.APPROVED)
        self.assertFalse(output.decision.approved)
        self.assertIn("focused check passed", output.customer_message)

    def test_full_plan_runs_all_mandatory_checks_even_when_model_selects_none(self):
        case = catalog_case(mode=ValidationMode.COMPLETE)
        model = ScriptedToolModel(selection="none")
        output = ValidationAgent(model).invoke(
            AgentState(question="Validate this complete design."), case,
        )
        self.assertEqual(output.decision.route, DecisionRoute.TECHNICAL_ERROR)
        self.assertFalse(output.decision.approved)
        self.assertEqual(
            {result.check.value for result in output.decision.check_results},
            {"catalog", "inventory", "compatibility", "adaptation", "price"},
        )

    def test_parallel_catalog_and_inventory_tools_share_one_request_scoped_provider_result(self):
        from agents.validation.contracts import CatalogCandidate, DatabaseComponentEvidence, DatabaseEvidence
        from agents.validation.orchestrator import ValidationOrchestrator
        from agents.validation.schemas import (
            CheckName, InventoryCheckInput, RequestedComponent, ValidationCase,
        )

        case = ValidationCase(
            mode=ValidationMode.FOCUSED,
            catalog_requests=[{
                "component_type": "stone", "requested_attributes": {"gem": "sapphire"},
            }],
            inventory_request=InventoryCheckInput(components=[
                RequestedComponent(component_type="stone", component_id=None, quantity=1),
            ]),
        )

        class CountingProvider:
            catalog_calls = 0
            inventory_calls = 0

            def catalog_candidates(self, request):
                self.catalog_calls += 1
                time.sleep(0.03)
                return DatabaseEvidence(
                    evidence_id="parallel-catalog",
                    request_fingerprint=request.request_fingerprint,
                    observed_at=datetime.now(timezone.utc),
                    is_authoritative=True, is_current=True,
                    operation="catalog", query_status="succeeded", result_complete=True,
                    catalog_candidates=[CatalogCandidate(
                        component_id="synthetic-sapphire", component_type="stone",
                        attributes={"gem": "sapphire"},
                    )],
                )

            def inventory_snapshot(self, request):
                self.inventory_calls += 1
                component = request.components[0]
                return DatabaseEvidence(
                    evidence_id="parallel-inventory",
                    request_fingerprint=request.request_fingerprint,
                    observed_at=datetime.now(timezone.utc),
                    is_authoritative=True, is_current=True,
                    operation="inventory", query_status="succeeded", result_complete=True,
                    components=[DatabaseComponentEvidence(
                        component_id=component.component_id,
                        component_type=component.component_type,
                        requested_quantity=component.quantity,
                        available_quantity=2,
                    )],
                )

        provider = CountingProvider()
        orchestrator = ValidationOrchestrator(case, database_provider=provider)
        with ThreadPoolExecutor(max_workers=2) as pool:
            catalog_future = pool.submit(orchestrator.check, CheckName.CATALOG)
            inventory_future = pool.submit(orchestrator.check, CheckName.INVENTORY)
            catalog_result = catalog_future.result()
            inventory_result = inventory_future.result()

        decision = orchestrator.run_all()
        self.assertEqual(catalog_result.catalog_matches[0].selected_component_id, "synthetic-sapphire")
        self.assertEqual(inventory_result.inventory_components[0].component_id, "synthetic-sapphire")
        self.assertEqual(inventory_result.inventory_components[0].available_quantity, 2)
        self.assertFalse(decision.approved)
        self.assertEqual(provider.catalog_calls, 1)
        self.assertEqual(provider.inventory_calls, 1)

    def test_rate_limited_react_model_is_not_retried_or_treated_as_evidence(self):
        case = catalog_case()
        provider = MockDatabaseProvider(catalog_evidence(case))
        model = RateLimitedModel()
        output = ValidationAgent(model, database_provider=provider).invoke(
            AgentState(question="Check this gemstone."), case,
        )
        self.assertEqual(model.calls, 1)
        self.assertEqual(provider.catalog_calls, 0)
        self.assertEqual(output.decision.route, DecisionRoute.TECHNICAL_ERROR)
        self.assertFalse(output.decision.approved)
        self.assertIsNone(output.decision.check_results[0].evidence)

    def test_model_failure_after_all_required_tools_preserves_deterministic_results(self):
        from agents.validation.schemas import InventoryCheckInput, RequestedComponent, ValidationCase

        case = ValidationCase(
            mode=ValidationMode.FOCUSED,
            catalog_requests=[{
                "component_type": "stone", "requested_attributes": {"gem": "sapphire"},
            }],
            inventory_request=InventoryCheckInput(components=[
                RequestedComponent(component_type="stone", component_id=None, quantity=2),
            ]),
        )
        provider = CatalogInventoryProvider()
        model = ToolThenFailModel(selected_tools=["validate_catalog", "validate_inventory"])
        output = ValidationAgent(model, database_provider=provider).invoke(
            AgentState(question="Check this sapphire and its stock."), case,
        )

        self.assertEqual(model.calls, 2)  # Selection followed by the failed narration round.
        self.assertEqual(provider.catalog_calls, 1)
        self.assertEqual(provider.inventory_calls, 1)
        self.assertEqual(output.decision.route, DecisionRoute.FOCUSED_CHECK_PASSED)
        self.assertFalse(output.decision.approved)
        checks = {item.check.value: item for item in output.decision.check_results}
        self.assertEqual(checks["catalog"].status.value, "passed")
        self.assertEqual(checks["inventory"].status.value, "passed")
        self.assertIsNotNone(checks["catalog"].evidence)
        self.assertIsNotNone(checks["inventory"].evidence)

    def test_model_failure_after_partial_evidence_preserves_it_and_marks_missing_check_technical(self):
        from agents.validation.schemas import InventoryCheckInput, RequestedComponent, ValidationCase

        case = ValidationCase(
            mode=ValidationMode.FOCUSED,
            catalog_requests=[{
                "component_type": "stone", "requested_attributes": {"gem": "sapphire"},
            }],
            inventory_request=InventoryCheckInput(components=[
                RequestedComponent(component_type="stone", component_id=None, quantity=2),
            ]),
        )
        provider = CatalogInventoryProvider()
        model = ToolThenFailModel(selected_tools=["validate_catalog"])
        output = ValidationAgent(model, database_provider=provider).invoke(
            AgentState(question="Check the sapphire catalog selection."), case,
        )

        checks = {item.check.value: item for item in output.decision.check_results}
        self.assertEqual(output.decision.route, DecisionRoute.TECHNICAL_ERROR)
        self.assertFalse(output.decision.approved)
        self.assertEqual(checks["catalog"].status.value, "passed")
        self.assertIsNotNone(checks["catalog"].evidence)
        self.assertEqual(checks["inventory"].status.value, "technical_error")
        self.assertIsNone(checks["inventory"].evidence)
        self.assertEqual(provider.catalog_calls, 1)
        self.assertEqual(provider.inventory_calls, 0)

    def test_model_failure_before_evidence_preserves_no_fabricated_results(self):
        from agents.validation.schemas import InventoryCheckInput, RequestedComponent, ValidationCase

        case = ValidationCase(
            mode=ValidationMode.FOCUSED,
            catalog_requests=[{
                "component_type": "stone", "requested_attributes": {"gem": "sapphire"},
            }],
            inventory_request=InventoryCheckInput(components=[
                RequestedComponent(component_type="stone", component_id=None, quantity=2),
            ]),
        )
        provider = CatalogInventoryProvider()
        model = RateLimitedModel()
        output = ValidationAgent(model, database_provider=provider).invoke(
            AgentState(question="Validate the catalog and inventory."), case,
        )

        checks = {item.check.value: item for item in output.decision.check_results}
        self.assertEqual(model.calls, 1)
        self.assertEqual(output.decision.route, DecisionRoute.TECHNICAL_ERROR)
        self.assertFalse(output.decision.approved)
        self.assertEqual(set(checks), {"catalog", "inventory"})
        self.assertTrue(all(item.status.value == "technical_error" for item in checks.values()))
        self.assertTrue(all(item.evidence is None for item in checks.values()))
        self.assertEqual(provider.catalog_calls, 0)
        self.assertEqual(provider.inventory_calls, 0)


if __name__ == "__main__":
    unittest.main()
