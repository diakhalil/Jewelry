"""Regression checks for dynamic replies, source grounding and atomic brief updates."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.requirements_agent.agent import update_requirements
from agents.requirements_agent.brief import Brief, Preference, RequirementsUpdate, apply_update
from agents.requirements_agent.tools import build_requirements_tools, check_required_fields, lookup_supported_options
from agents.shared.react import run_react_agent, tool_validation_feedback


class DynamicRequirementsTests(unittest.TestCase):
    def test_redundant_checks_are_not_advertised_to_the_model(self):
        names = {tool.name for tool in build_requirements_tools(Mock())}
        self.assertNotIn("check_required_fields", names)
        self.assertNotIn("check_preference_consistency", names)

    def test_validation_feedback_identifies_fields_without_customer_values(self):
        tool = check_required_fields.model_copy(update={"handle_validation_error": tool_validation_feedback})
        result = tool.invoke({"type": "tool_call", "id": "bad-input", "name": tool.name, "args": {
            "preferences": [{"field": "metal", "value": "PRIVATE_CUSTOMER_VALUE"}],
        }})
        self.assertEqual(result.status, "error")
        self.assertIn("preferences.0.intent", result.content)
        self.assertNotIn("PRIVATE_CUSTOMER_VALUE", result.content)

    def test_typed_final_tool_avoids_a_second_synthesis_call(self):
        class ScriptedModel(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

            def with_structured_output(self, schema, **kwargs):
                raise AssertionError("A valid final submission must not trigger another model call")

        model = ScriptedModel(responses=[AIMessage(content="", tool_calls=[{
            "name": "submit_final_response", "args": {"reply": "Which finish do you prefer?"}, "id": "final",
        }])])
        result = run_react_agent(model=model, tools=[], system_prompt="Collect customer preferences.",
                                 user_message="A ring", response_format=RequirementsUpdate)
        self.assertEqual(result["structured_response"].reply, "Which finish do you prefer?")

    def test_menu_selection_still_invokes_the_llm(self):
        saved = Brief(preferences=[Preference(field="jewelry_type", value="ring", intent="required")],
                      option_field="metal", options=["Silver"])
        decision = RequirementsUpdate(reply="What style do you have in mind?", replacements=[
            Preference(field="metal", value="Silver", intent="required")], missing=["style"])
        with patch("agents.requirements_agent.agent.run_react_agent", return_value={"structured_response": decision}) as runner:
            result = update_requirements("Silver", saved, [], Mock())
        runner.assert_called_once()
        self.assertEqual(result["answer"], decision.reply)
        self.assertEqual(result["brief"]["missing"], ["style"])

    def test_custom_choices_and_multiple_preferences_are_preserved(self):
        previous = Brief(preferences=[Preference(field="jewelry_type", value="ring", intent="required")])
        decision = RequirementsUpdate(reply="Would you like a matte finish?", replacements=[
            Preference(field="metal", value="Titanium", intent="required"),
            Preference(field="stone", value="Moissanite", intent="preferred"),
            Preference(field="cut", value="Marquise", intent="required")])
        result, reply = apply_update(previous, decision)
        self.assertEqual(result.value("metal"), "titanium")
        self.assertEqual(result.value("cut"), "marquise")
        self.assertEqual(result.value("jewelry_type"), "ring")
        self.assertEqual(previous.value("metal"), "")
        self.assertEqual(reply, decision.reply)

    def test_ungrounded_buttons_are_removed(self):
        decision = RequirementsUpdate(reply="Choose a verified material.", options=["Silver", "Invented metal"])
        observation = ToolMessage(content='{"answer":"Available material: Silver. Invented metal is unavailable.","options":["Silver"]}', name="consult_database_agent", tool_call_id="catalog")
        with patch("agents.requirements_agent.agent.run_react_agent", return_value={"structured_response": decision, "messages": [observation]}):
            result = update_requirements("Which materials?", None, [], Mock())
        self.assertEqual(result["brief"]["options"], ["Silver"])

    def test_builder_metadata_cannot_supply_live_metal_or_gem_lists(self):
        result = lookup_supported_options.invoke({"jewelry_type": "ring"})
        self.assertNotIn("metals", result["technical_configuration"])
        self.assertNotIn("natural_stones", result["technical_configuration"])
        self.assertNotIn("lab_colors", result["technical_configuration"])

    def test_catalog_delegation_uses_database_agent_and_reuses_evidence(self):
        with patch("agents.db_agent.agent.answer_database_question", return_value={"answer": "No matching listings", "tables": [], "row_count": 0}) as database:
            delegate = next(tool for tool in build_requirements_tools(Mock()) if tool.name == "consult_database_agent")
            delegate.invoke({"question": "Available materials?"})
            result = delegate.invoke({"question": "Available gemstones?"})
        database.assert_called_once()
        self.assertTrue(result["reused_evidence"])

    def test_failed_model_does_not_mutate_saved_brief(self):
        saved = Brief(preferences=[Preference(field="metal", value="Silver", intent="required")])
        original = saved.model_dump()
        with patch("agents.requirements_agent.agent.run_react_agent", side_effect=RuntimeError("unavailable")):
            with self.assertRaises(RuntimeError):
                update_requirements("Change to gold", saved, [], Mock())
        self.assertEqual(saved.model_dump(), original)
