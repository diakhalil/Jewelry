"""Tests for the LLM-driven requirements brief workflow."""

import json
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, ToolMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.requirements_agent import agent as requirements_agent  # noqa: E402
from agents.requirements_agent.brief import Brief, Preference, RequirementsUpdate, apply_update  # noqa: E402


def _preference(field, value, intent="required", **kwargs):
    return Preference(field=field, value=value, intent=intent, **kwargs)


def _update(*preferences, **kwargs):
    return RequirementsUpdate(
        replacements=list(preferences),
        reply=kwargs.pop("reply", "Saved your preferences."),
        **kwargs,
    )


def test_apply_update_replaces_only_the_named_facet_and_keeps_model_missing_fields():
    saved = Brief(preferences=[
        _preference("jewelry_type", "ring"),
        _preference("metal", "silver"),
        _preference("stone", "sapphire"),
    ])
    update = _update(
        _preference("stone", "ruby"),
        missing=["ring_size"],
        question="What is your US ring size?",
    )

    updated, answer = apply_update(saved, update, "Change the stone to ruby.")

    assert [(item.field, item.value) for item in updated.preferences] == [
        ("jewelry_type", "ring"), ("metal", "silver"), ("stone", "ruby"),
    ]
    assert updated.missing == ["ring_size"]
    assert updated.next_question == "What is your US ring size?"
    assert updated.status == "collecting"
    assert answer == "Saved your preferences."


def test_preference_normalizes_explicit_measurement_but_does_not_infer_currency():
    measurement = _preference("measurement", "17.3 millimeters")
    budget = _preference("budget_max", "$10", amount=10)

    assert (measurement.amount, measurement.unit) == (17.3, "mm")
    assert budget.unit is None


def test_no_model_returns_saved_brief_without_claiming_an_update():
    saved = Brief(preferences=[_preference("metal", "silver")])

    result = requirements_agent.update_requirements(
        "Change the stone.", saved, [], model=None,
    )

    assert result["brief"] == saved.model_dump()
    assert "needs a configured Gemini or Ollama model" in result["answer"]


def test_react_parses_final_json_without_structured_output_prefill(monkeypatch):
    payload = _update(_preference("jewelry_type", "ring"), _preference("metal", "14K Gold"))
    observed = {}

    def fake_runner(**kwargs):
        observed.update(kwargs)
        return {"messages": [AIMessage(content=payload.model_dump_json())]}

    monkeypatch.setattr(requirements_agent, "run_react_agent", fake_runner)
    result = requirements_agent.update_requirements(
        "I want a 14K gold ring.", None, [], model=object(),
    )

    assert "response_format" not in observed
    assert "Use informational for a purely informational request" in observed["system_prompt"]
    assert {item["field"] for item in result["brief"]["preferences"]} == {"jewelry_type", "metal"}


def test_react_rejects_malformed_final_json(monkeypatch):
    monkeypatch.setattr(
        requirements_agent,
        "run_react_agent",
        lambda **_kwargs: {"messages": [AIMessage(content="not a RequirementsUpdate JSON object")]},
    )

    with pytest.raises(RuntimeError, match="invalid RequirementsUpdate JSON"):
        requirements_agent.update_requirements("I want a ring.", None, [], model=object())


def test_options_are_kept_only_when_present_in_current_tool_evidence(monkeypatch):
    payload = _update(
        _preference("metal", "silver"),
        options=["silver", "platinum"],
        option_field="metal",
    )
    tool_message = ToolMessage(
        name="lookup_supported_options",
        tool_call_id="options-1",
        content=json.dumps({"technical_configuration": {"metals": ["silver", "gold"]}}),
    )
    monkeypatch.setattr(
        requirements_agent,
        "run_react_agent",
        lambda **_kwargs: {"messages": [tool_message], "structured_response": payload},
    )

    result = requirements_agent.update_requirements(
        "I prefer silver.", None, [], model=object(),
    )

    assert result["brief"]["options"] == ["silver"]
    assert result["brief"]["option_field"] == "metal"
