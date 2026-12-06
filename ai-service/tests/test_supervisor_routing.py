"""Focused tests for local supervisor routing safeguards."""

import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.supervisor.supervisor import (  # noqa: E402
    SUPERVISOR_SYSTEM_PROMPT,
    FocusedInventoryIntent,
    SupervisorDecision,
    decide_route,
)


def test_explicit_3d_compatibility_is_not_routed_as_catalog_search():
    decision = decide_route(
        "Is this ring compatible with the 3D generator and its catalog components?",
        current_design=None,
        conversation_history=[],
        model=None,
    )

    assert decision.route == "jewelry_design"
    assert "not a catalog-availability question" in SUPERVISOR_SYSTEM_PROMPT


def test_3d_compatibility_followup_uses_the_current_design():
    decision = decide_route(
        "Will it work with the 3D builder?",
        current_design={"kind": "ring"},
        conversation_history=[],
        model=None,
    )

    assert decision.route == "jewelry_design"


@pytest.mark.parametrize("message", [
    "I don't want solitaire, give me other options",
    "halo",
])
def test_pending_3d_style_question_keeps_short_answers_in_the_3d_workflow(message):
    decision = decide_route(
        message,
        current_design={"kind": "ring", "pending_3d_field": "style"},
        conversation_history=[
            {"role": "assistant", "content": "What style would you like, such as solitaire?"},
        ],
        model=None,
    )

    assert decision.route == "jewelry_design"


def test_explicit_knowledge_question_can_interrupt_a_pending_3d_question():
    decision = decide_route(
        "How should I clean pearl jewelry?",
        current_design={"kind": "ring", "pending_3d_field": "style"},
        conversation_history=[],
        model=None,
    )

    assert decision.route == "knowledge"


def test_explicit_design_validation_with_saved_brief_bypasses_product_search():
    decision = decide_route(
        "Please validate my ring design.", current_design=None,
        conversation_history=[], model=None,
        requirements_brief={"status": "ready", "preferences": [{"field": "metal", "value": "14K Gold"}]},
    )
    assert decision.route == "jewelry_design"


def test_validation_without_design_context_collects_requirements():
    decision = decide_route(
        "Please validate my ring design.", current_design=None,
        conversation_history=[], model=None, requirements_brief=None,
    )
    assert decision.route == "requirements"


@pytest.mark.parametrize("brief", [None, {"status": "ready", "preferences": [
    {"field": "stone", "value": "ruby", "intent": "required"},
]}])
def test_focused_inventory_routes_directly_to_validation_even_with_saved_brief(brief):
    decision = decide_route(
        "Check inventory for one round ruby.", current_design=None,
        conversation_history=[], model=object(), requirements_brief=brief,
    )
    assert decision.route == "validation"


def test_unrecognized_inventory_wording_uses_structured_interpretation_then_routes_validation():
    intent = FocusedInventoryIntent(components=[{
        "component_type": "stone",
        "requested_attributes": {"gem": "emerald", "cut": "cushion-cut"},
        "quantity": 3,
        "quantity_evidence": "3 cushion-cut emeralds",
    }])
    decision = SupervisorDecision(route="validation", focused_inventory_intent=intent)

    class StructuredModel:
        calls = 0
        def with_structured_output(self, schema):
            assert schema is SupervisorDecision
            return self
        def with_config(self, _config):
            return self
        def invoke(self, _messages, **_kwargs):
            self.calls += 1
            return decision

    model = StructuredModel()
    routed = decide_route(
        "Please verify stock for 3 cushion-cut emeralds.", None, [], model,
    )
    assert routed.route == "validation"
    assert routed.focused_inventory_intent == intent
    assert model.calls == 1


def test_ambiguous_stock_request_routes_to_validation_for_clarification():
    decision = decide_route("Can you check inventory?", None, [], model=None)
    assert decision.route == "validation"


def test_complete_design_validation_with_saved_brief_still_routes_to_3d_validation_handoff():
    decision = decide_route(
        "Run complete validation for this ring design.", current_design=None,
        conversation_history=[], model=object(),
        requirements_brief={"status": "ready", "preferences": [
            {"field": "stone", "value": "ruby", "intent": "required"},
        ]},
    )
    assert decision.route == "jewelry_design"


def test_budgeted_design_request_is_requirements_not_live_price_claim():
    decision = decide_route(
        "I want a gold ring with a maximum budget of $10.",
        current_design=None,
        conversation_history=[],
        model=None,
    )

    assert decision.route == "requirements"


def test_validation_wording_without_a_3d_request_is_not_a_preview_request():
    prompt = " ".join(SUPERVISOR_SYSTEM_PROMPT.split())
    assert "does not by itself ask for a 3D preview" in prompt
    assert "under $10. Can you validate" in prompt
    assert "How many sapphires are in stock?" in prompt
    assert "focused inventory validation goes to validation v2" in prompt.casefold()
