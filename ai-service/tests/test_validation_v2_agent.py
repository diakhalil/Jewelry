"""Shared ReAct Agent tests with a local scripted LangChain chat model."""

import unittest
import sys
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
        self.assertEqual(model.calls, 2)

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


if __name__ == "__main__":
    unittest.main()
