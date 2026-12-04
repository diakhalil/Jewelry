"""Regression tests for the 3D agent's shared state and Gemini-compatible ReAct output."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from langchain_core.messages import AIMessage  # noqa: E402

from agents.jewelry_3d import agent as jewelry_agent  # noqa: E402
from agents.shared.state import AgentState  # noqa: E402


def test_specialist_normalizes_shared_pydantic_state_before_reading_it(monkeypatch):
    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    instance.model = object()
    instance.provider = "gemini"
    called = {}

    def fake_react(state):
        called["state"] = state
        return {"result": "ok"}

    monkeypatch.setattr(instance, "_react", fake_react)
    result = instance._run_specialist(AgentState(question="Check this design."))

    assert result == {"result": "ok"}
    assert isinstance(called["state"], dict)
    assert called["state"]["question"] == "Check this design."


def test_3d_react_uses_final_json_without_structured_output_prefill(monkeypatch):
    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    instance.model = object()
    instance.provider = "gemini"
    instance.component_lookup_tool = object()
    instance.assembly_planner_tool = object()
    instance.material_mapper_tool = object()
    observed = {}

    def fake_runner(**kwargs):
        observed.update(kwargs)
        return {"messages": [AIMessage(content=json.dumps({
            "route": "clarification",
            "clarification": "What inner diameter in millimeters would you like?",
            "missing_fields": ["ring_size"],
        }))]}

    monkeypatch.setattr(jewelry_agent, "run_react_agent", fake_runner)
    result = instance._react({
        "question": "Is this compatible with the 3D generator?",
        "conversation_history": [],
        "inventory": [],
        "materials": [],
        "trace": [],
    })

    assert "response_format" not in observed
    assert "exactly one JSON object" in observed["system_prompt"]
    assert result["result"].route == "clarification"
    assert result["result"].missing_fields == ["ring_size"]


def test_3d_react_rejects_malformed_final_json(monkeypatch):
    import pytest

    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    instance.model = object()
    instance.provider = "gemini"
    instance.component_lookup_tool = object()
    instance.assembly_planner_tool = object()
    instance.material_mapper_tool = object()
    monkeypatch.setattr(
        jewelry_agent,
        "run_react_agent",
        lambda **_kwargs: {"messages": [AIMessage(content="not json")]},
    )

    with pytest.raises(RuntimeError, match="invalid InterpretationResult JSON"):
        instance._react({
            "question": "Check compatibility.",
            "conversation_history": [],
            "inventory": [],
            "materials": [],
            "trace": [],
        })


def test_3d_react_accepts_schema_valid_json_wrapped_in_provider_prose():
    payload = {
        "route": "clarification",
        "clarification": "Please confirm a supported ring size.",
        "missing_fields": ["ring_size"],
    }
    parsed = jewelry_agent._parse_final_interpretation([
        AIMessage(content="Here is the requested result:\\n" + json.dumps(payload)),
    ])
    assert parsed.route == "clarification"
    assert parsed.missing_fields == ["ring_size"]


def test_local_fallback_does_not_invent_style_grade_or_convert_ring_diameter():
    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    state = {
        "requirements_brief": {"preferences": [
            {"field": "jewelry_type", "value": "ring", "intent": "required"},
            {"field": "style", "value": "Celeste Solitaire", "intent": "required"},
            {"field": "metal", "value": "14K Gold", "intent": "required"},
            {"field": "measurement", "value": "16 mm inner diameter", "intent": "required"},
        ]},
    }
    result = instance._local_fallback(state)
    assert result["result"].route == "clarification"
    assert result["assembly"] is None
    assert set(result["result"].missing_fields) == {
        "approved_style_mapping",
        "approved_metal_grade_mapping",
        "confirmed_us_ring_size_or_approved_diameter_mapping",
    }

def test_local_fallback_does_not_invent_mappings_from_a_fresh_turn_without_a_brief():
    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    state = {
        "question": "Ring, Celeste Solitaire, 14K Gold, inner diameter 16 mm, one ruby.",
        "requirements_brief": None,
    }
    result = instance._local_fallback(state)
    assert result["result"].route == "clarification"
    assert result["assembly"] is None
    assert set(result["result"].missing_fields) == {
        "approved_style_mapping",
        "approved_metal_grade_mapping",
        "confirmed_us_ring_size_or_approved_diameter_mapping",
    }