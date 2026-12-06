"""Exercise Requirements completion through the shared ReAct runner, offline."""
from unittest.mock import Mock

import pytest
from langchain_core.messages import ToolMessage

from test_3d_rag_recovery import ScriptedModel, call
from agents.requirements_agent import agent as module
from agents.requirements_agent.intake.catalog import Catalog


def catalog():
    # Small contract fixture; no live inventory or production defaults.
    return Catalog(rules=[
        {"field": "jewelry_type", "when": {}, "options": ["ring"]},
        {"field": "metal", "when": {"jewelry_type": ["ring"]}, "source": "metals"},
        {"field": "measurement", "when": {"jewelry_type": ["ring"]}, "options": ["17 mm"], "unit": "mm"},
        {"field": "ring_size", "when": {"jewelry_type": ["ring"]}, "required": False},
        {"field": "budget_max", "when": {}, "required": False, "numeric": True},
    ], inventory={"metals": [{"value": "silver"}]})


def test_revision_panel_finishes_without_redundant_lookups_or_readiness_override(monkeypatch):
    loader = Mock(return_value=catalog())
    monkeypatch.setattr(module, "load_catalog", loader)
    model = ScriptedModel(responses=[
        call("ReviseDesignBrief", {"replacements": [
            {"field": "jewelry_type", "value": "ring", "intent": "required"},
            {"field": "metal", "value": "silver", "intent": "required"},
            {"field": "ring_size", "value": "US 7", "intent": "required"},
            {"field": "budget_max", "value": "USD 413", "amount": 413, "unit": "USD", "intent": "required"},
        ]}),
        call("submit_final_response", {"reply": "Which inner diameter should the storefront use?", "ready": True,
            "replacements": [{"field": "metal", "value": "unverified material", "intent": "required"}]}),
    ])
    result = module.update_requirements("A silver ring, US size 7, budget USD 413.", None, [], model)
    assert len(model.seen) == 2
    loader.assert_called_once()
    assert result["answer"] == "Which inner diameter should the storefront use?"
    assert result["brief"]["status"] == "collecting"
    assert result["brief"]["missing"] == ["measurement"]
    prefs = {p["field"]: p for p in result["brief"]["preferences"]}
    assert prefs["metal"]["value"] == "silver"
    assert prefs["ring_size"]["value"] == "US 7"
    assert prefs["budget_max"]["amount"] == 413 and prefs["budget_max"]["unit"] == "USD"
    observations = [m for m in model.seen[-1] if isinstance(m, ToolMessage)]
    assert [m.name for m in observations] == ["ReviseDesignBrief"]


def test_rejected_choice_can_finish_with_model_clarification_and_prior_state(monkeypatch):
    monkeypatch.setattr(module, "load_catalog", lambda: catalog())
    previous = {"preferences": [
        {"field": "jewelry_type", "value": "ring", "intent": "required"},
        {"field": "metal", "value": "silver", "intent": "required"},
    ]}
    model = ScriptedModel(responses=[
        call("ReviseDesignBrief", {"replacements": [{"field": "metal", "value": "unavailable", "intent": "required"}]}),
        call("submit_final_response", {"reply": "That material was not verified. Shall we keep your current metal?"}),
    ])
    result = module.update_requirements("Change my metal to unavailable.", previous, [], model)
    assert len(model.seen) == 2
    assert next(p["value"] for p in result["brief"]["preferences"] if p["field"] == "metal") == "silver"
    assert result["brief"]["pending_options"] == ["metal"]
    assert result["answer"].startswith("That material was not verified.")
    import json
    observation = next(m for m in model.seen[-1] if isinstance(m, ToolMessage))
    assert json.loads(observation.content)["rejected_field_options"]["metal"] == ["silver"]


def test_lookup_evidence_finishes_without_another_lookup_or_invented_options(monkeypatch):
    monkeypatch.setattr(module, "load_catalog", lambda: catalog())
    model = ScriptedModel(responses=[
        call("LookupSupportedOptions", {"field": "metal", "context": [{"field": "jewelry_type", "value": "ring"}]}),
        call("submit_final_response", {"reply": "The verified material is shown below.", "options": ["invented"]}),
    ])
    result = module.update_requirements("What materials are offered for a ring?", None, [], model)
    assert len(model.seen) == 2
    assert result["brief"]["preferences"] == []
    assert result["brief"]["options"] == ["silver"]


def test_general_preferences_can_submit_directly_without_synthesis_or_catalog(monkeypatch):
    loader = Mock(side_effect=AssertionError("No catalog lookup needed"))
    monkeypatch.setattr(module, "load_catalog", loader)
    model = ScriptedModel(responses=[call("submit_final_response", {
        "reply": "What size would you like?", "missing": ["ring_size"],
        "replacements": [{"field": "metal", "value": "custom alloy", "intent": "required"}],
    })])
    result = module.update_requirements("Use a custom alloy.", None, [], model)
    assert len(model.seen) == 1
    assert result["brief"]["preferences"][0]["value"] == "custom alloy"
    assert result["brief"]["missing"] == ["ring_size"]
    loader.assert_not_called()


def test_invalid_final_submission_cannot_save_unvalidated_preferences():
    model = ScriptedModel(responses=[
        call("submit_final_response", {"reply": "A reply", "replacements": [{"field": "metal", "value": "silver", "intent": "invalid"}]}),
        call("submit_final_response", {"reply": "Which size do you prefer?", "missing": ["ring_size"]}),
    ])
    previous = {"preferences": [{"field": "metal", "value": "gold", "intent": "required"}]}
    with pytest.raises(RuntimeError, match="final update message"):
        module.update_requirements("I want a ring.", previous, [], model)
    assert len(model.seen) == 1
    assert previous["preferences"][0]["value"] == "gold"


def test_closing_slots_remove_extra_lookups_without_increasing_reasoning_limit(monkeypatch):
    from pydantic import Field
    class BindingModel(ScriptedModel):
        bindings: list = Field(default_factory=list)
        def bind_tools(self, tools, **kwargs):
            self.bindings.append(({tool.name for tool in tools}, kwargs.get("tool_choice")))
            return self
    monkeypatch.setattr(module, "load_catalog", lambda: catalog())
    model = BindingModel(responses=[
        call("lookup_supported_options", {"jewelry_type": "ring"}),
        call("LookupSupportedOptions", {"field": "jewelry_type"}),
        call("LookupSupportedOptions", {"field": "metal", "context": [{"field": "jewelry_type", "value": "ring"}]}),
        call("ReviseDesignBrief", {"replacements": [
            {"field": "jewelry_type", "value": "ring", "intent": "required"},
            {"field": "metal", "value": "silver", "intent": "required"},
        ]}),
        call("submit_final_response", {"reply": "Which inner diameter would you like?"}),
    ])
    result = module.update_requirements("A silver ring.", None, [], model)
    assert module.MAX_TOOL_ITERATIONS == 4
    assert len(model.seen) == 5
    assert model.bindings[-2] == ({"ReviseDesignBrief", "submit_final_response"}, "any")
    assert model.bindings[-1] == ({"submit_final_response"}, "submit_final_response")
    assert result["brief"]["preferences"][1]["value"] == "silver"
    assert result["brief"]["missing"] == ["measurement"]
