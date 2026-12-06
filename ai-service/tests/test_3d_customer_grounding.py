"""All-in-one requests: the 3D agent never asks customer questions itself during intake.

Missing or invented choices are handed to the Requirements agent, which owns the
brief and the database-backed options panel.
"""
from types import SimpleNamespace
from unittest.mock import Mock

from test_3d_integration_policy import instance, module
from test_3d_rag_recovery import agent, call
from agents.supervisor.graph import route_after_validation

FIRST = "I want a celeste ring with diamter 14 mm and princess cut sapphire gemstone"
SECOND = "gold"


def solitaire(**updates):
    return module.CandidateJewelryDesign.model_validate({
        "kind": "ring", "style": "solitaire", "metal": "gold", "gem": "sapphire",
        "gemstone_shape": "princess", "ring_inner_diameter_mm": 14.0, **updates,
    }).model_dump()


def state(question, history=(), current=None, brief=None):
    return {"question": question, "current_design": current, "inventory": [], "materials": [], "trace": [],
            "requirements_brief": brief,
            "conversation_history": [{"role": "user", "content": text} for text in history]}


def submit(design, **extra):
    return call("submit_final_response", {"route": "configuration", "design": design, **extra})


def test_invented_metal_is_handed_to_requirements_without_hardcoded_options():
    result = agent([submit(solitaire())])._react(state(FIRST))
    output = result["result"]
    assert output.route == "clarification" and output.handoff == "requirements"
    assert output.missing_fields == ["metal"] and output.options == []
    assert output.draft["metal"] is None and output.draft["gem"] == "sapphire"
    assert result["assembly"] is None


def test_any_3d_question_during_intake_goes_to_requirements():
    question = call("submit_final_response", {"route": "clarification", "missing_fields": ["metal"],
                                              "clarification": "Which metal?", "options": ["gold"]})
    output = agent([question])._react(state(FIRST))["result"]
    assert output.handoff == "requirements" and output.options == []


def test_3d_keeps_its_own_questions_for_a_confirmed_design_revision():
    question = call("submit_final_response", {"route": "clarification", "missing_fields": ["stone_count"],
                                              "clarification": "How many?"})
    output = agent([question])._react(state("change it", [], solitaire()))["result"]
    assert output.route == "clarification" and output.handoff is None


def test_model_cannot_set_the_server_owned_handoff_flag():
    output = agent([submit(solitaire(), handoff="requirements")])._react(
        state(FIRST + " in gold", brief={"status": "ready"}))["result"]
    assert output.route == "configuration" and output.handoff is None


def test_customer_stated_choices_are_accepted():
    previous = {**solitaire(metal="silver"), "pending_3d_field": "metal"}
    result = agent([submit(solitaire())])._react(state(SECOND, [FIRST], previous))
    assert result["result"].route == "configuration"


def test_rose_gold_does_not_ground_plain_gold():
    output = agent([submit(solitaire(gem="ruby"))])._react(state("a rose gold ruby ring, 14 mm"))["result"]
    assert output.missing_fields == ["metal"]


def configured(question, design, history=()):
    design = module.CandidateJewelryDesign.model_validate(design)
    return {**state(question, history), "result": module.InterpretationResult(
        route="configuration", design=design), "assembly": None}


def test_invented_color_is_handed_to_requirements(monkeypatch):
    monkeypatch.setattr(module, "query_stone_color_hex", Mock(side_effect=AssertionError("not a customer color")))
    result = instance()._validate(configured(SECOND, solitaire(gemstone_color="Sapphire-Blue"), [FIRST]))
    output = result["result"]
    assert output.handoff == "requirements" and output.missing_fields == ["color"]
    assert output.draft["gemstone_color"] is None and result["assembly"] is None


def test_customer_selected_color_reaches_the_preview(monkeypatch):
    monkeypatch.setattr(module, "query_stone_color_hex", Mock(return_value="#0F52BA"))
    result = instance()._validate(configured("Traditional", solitaire(gemstone_color="Traditional"), [FIRST, SECOND]))
    assert result["result"].route == "configuration"
    assert result["result"].design.gemstone_color_hex == "#0F52BA"


def test_validation_handoff_runs_requirements_at_most_once_per_turn():
    handoff = SimpleNamespace(handoff="requirements")
    assert route_after_validation(SimpleNamespace(result=handoff, trace=[])) == "supervisor"
    ran = [{"stage": "requirements.agent"}]
    assert route_after_validation(SimpleNamespace(result=handoff, trace=ran)) == "output_guard"
    assert route_after_validation(SimpleNamespace(result=SimpleNamespace(handoff=None), trace=[])) == "output_guard"


def test_supervisor_sends_a_handoff_to_requirements_then_continues_when_ready():
    item = instance()
    clarification = module.InterpretationResult(route="clarification", handoff="requirements")
    first = item._supervisor(module.AgentState(question=FIRST, result=clarification))
    assert first["next_node"] == "requirements_agent"

    trace = [*first["trace"], {"stage": "requirements.agent"}]
    requirements = module.InterpretationResult(route="requirements", answer="Which metal?")
    collecting = item._supervisor(module.AgentState(question=FIRST, result=requirements, trace=trace,
                                                    requirements_brief={"status": "collecting"}))
    assert collecting["next_node"] == "end"
    ready = item._supervisor(module.AgentState(question=FIRST, result=requirements, trace=trace,
                                               requirements_brief={"status": "ready"}))
    assert ready["next_node"] == "jewelry_3d_agent"

    again = item._supervisor(module.AgentState(question=FIRST, result=clarification, trace=trace))
    assert again["next_node"] == "end"
