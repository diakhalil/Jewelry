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


def test_3d_react_requests_shared_validated_output_and_renderer_rules(monkeypatch):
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

    assert observed["response_format"] is jewelry_agent.InterpretationResult
    assert "not 8 <= self.stone_count <= 32" in observed["user_message"].content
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


def test_3d_delegates_catalog_and_returns_invalid_assembly_feedback(monkeypatch):
    from langchain_core.tools import StructuredTool

    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    instance.model = object()
    instance.provider = "gemini"
    instance.component_lookup_tool = object()
    instance.material_mapper_tool = object()
    instance.assembly_planner_tool = StructuredTool.from_function(
        func=jewelry_agent.plan_assembly_tool, name="modular_3d_assembly_planner",
        description="Plan assembly", args_schema=jewelry_agent.AssemblyPlannerToolInput,
        handle_tool_error=True,
    )
    received = []
    monkeypatch.setattr(jewelry_agent, "answer_database_question", lambda question, model:
        received.append((question, model)) or {"answer": "Catalog evidence", "sources": []})

    def runner(**kwargs):
        tools = {tool.name: tool for tool in kwargs["tools"] if hasattr(tool, "name")}
        query = "Recommend a rose gold ring with a white lab-grown diamond under $1500."
        evidence = tools["consult_database_agent"].invoke({"question": query})
        assert evidence["answer"] == "Catalog evidence"
        feedback = tools["modular_3d_assembly_planner"].invoke({"design": {
            "kind": "ring", "style": "solitaire", "metal": "rose-gold", "gem": "diamond",
            "diamond_color": "white", "ring_size": 7,
        }, "components": []})
        assert "successful component lookup" in feedback
        assert received == [(query, instance.model)]
        return {"messages": [], "structured_response": jewelry_agent.InterpretationResult(
            route="clarification", clarification="Please clarify the requested catalog choice.")}

    monkeypatch.setattr(jewelry_agent, "run_react_agent", runner)
    instance._react({"question": "Recommend and generate", "conversation_history": [],
                     "inventory": [], "materials": [], "trace": []})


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


def test_trusted_validation_runs_without_keyword_and_blocks_rejected_preview(monkeypatch):
    from types import SimpleNamespace
    from agents.validation.schemas import TrustedValidationInputs

    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    instance.model = object()
    instance.database_evidence_provider = None
    instance.pricing_evidence_provider = None
    instance.three_d_evidence_provider = None
    observed = []

    def validate(state, **kwargs):
        observed.append(state)
        return SimpleNamespace(result={"route": "clarification", "clarification": "Validation rejected this design."},
                               decision=SimpleNamespace(approved=False))

    monkeypatch.setattr(jewelry_agent, "validate_supervisor_state", validate)
    design = jewelry_agent.CandidateJewelryDesign(kind="ring", style="solitaire", metal="rose-gold",
                                                gem="diamond", diamond_color="white", ring_size=7)
    result = instance._validate({
        "question": "Generate the preview.", "trusted_validation_inputs": TrustedValidationInputs(),
        "assembly": jewelry_agent.plan_assembly(design.model_dump(), jewelry_agent.lookup_components(design.model_dump())),
        "result": jewelry_agent.InterpretationResult(route="configuration", design={
            "kind": "ring", "style": "solitaire", "metal": "rose-gold", "gem": "diamond",
            "diamond_color": "white", "ring_size": 7,
        }),
    })
    assert len(observed) == 1
    assert result["result"].route == "clarification"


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
