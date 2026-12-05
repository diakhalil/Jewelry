"""Offline integration/security tests; no provider or catalog records fabricated."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, ToolMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agents.jewelry_3d import agent as module
from agents.jewelry_3d.integration_policy import full_validation_required, validation_case, validation_binding
from agents.validation.schemas import ValidationDecision


def configured_state(**updates):
    design = module.CandidateJewelryDesign(kind="ring", style="tennis", metal="gold", gem="diamond",
                                          diamond_color="white", stone_count=12, ring_size=7)
    state = {"question": "Generate this ring preview", "result": module.InterpretationResult(
        route="configuration", design=design), "assembly": module.plan_assembly(
            design.model_dump(), module.lookup_components(design.model_dump())),
        "inventory": [{"gem": "diamond", "qty": 32}], "trace": []}
    state.update(updates)
    return state


def instance():
    item = object.__new__(module.ConfigurationAgent)
    item.model = object()
    item.provider = "gemini"
    item.database_evidence_provider = item.pricing_evidence_provider = item.three_d_evidence_provider = None
    return item


@pytest.mark.parametrize("question", ["Generate under $1500", "Approve this catalog design",
    "Recommend an engagement ring", "Check affordability", "Generate below 1500", "Quote this ring"])
def test_llm_preview_cannot_relax_server_policy(question):
    state = configured_state(question=question)
    assert full_validation_required(state, state["result"])


def test_scope_persists_on_revisions_but_plain_geometry_needs_no_extra_llm():
    state = configured_state()
    assert not full_validation_required(state, state["result"])
    state["current_design"] = {"_requires_full_validation": True}
    assert full_validation_required(state, state["result"])


def test_plain_preview_ignores_model_escalation_and_stale_decision(monkeypatch):
    design = module.CandidateJewelryDesign(kind="ring", style="plain", metal="rose-gold", gem="none", ring_size=6)
    state = configured_state(question="Generate a plain rose gold ring without gemstones, US ring size 6.",
        thread_id="new-independent-thread", current_design=None, requirements_brief=None, conversation_history=[],
        validation_decision={"approved": True}, result=module.InterpretationResult(
            route="configuration", validation_mode="complete", design=design),
        assembly=module.plan_assembly(design.model_dump(), module.lookup_components(design.model_dump())))
    forbidden = Mock(side_effect=AssertionError("Preview must not invoke commercial validation"))
    monkeypatch.setattr(module, "run_validation_agent", forbidden)
    monkeypatch.setattr(module, "validate_supervisor_state", forbidden)
    result = instance()._validate(state)
    assert result["result"].route == "configuration"
    assert result["result"].validation_mode == "preview" and result["assembly"] is not None
    assert result["validation_decision"] is None
    forbidden.assert_not_called()


def test_explicit_full_validation_remains_required_without_llm_escalation():
    state = configured_state(question="Generate and perform full commercial validation")
    assert full_validation_required(state)


@pytest.mark.parametrize("complete", [False, True])
@pytest.mark.parametrize("defect", ["size", "dimension", "position", "count", "appearance", "missing"])
def test_preflight_precedes_every_validation_path(monkeypatch, complete, defect):
    state = configured_state(question="Generate with budget $1500" if complete else "Generate preview")
    if defect == "size":
        state["assembly"].ring_size = 8
    elif defect == "dimension":
        state["result"].design.band_width_mm = 3
    elif defect == "position":
        state["assembly"].transforms[0].position_mm[0] = 100
    elif defect == "count":
        state["assembly"].transforms.pop()
    elif defect == "appearance":
        state["assembly"].metal_material.color = [0, 0, 0]
    else:
        state["assembly"] = None
    provider = Mock(side_effect=AssertionError("Must reject before validation"))
    monkeypatch.setattr(module, "run_validation_agent", provider)
    monkeypatch.setattr(module, "validate_supervisor_state", provider)
    result = instance()._validate(state)
    assert result["result"].route == "clarification" and result["assembly"] is None
    assert result["validation_decision"] is None
    provider.assert_not_called()


def test_missing_configuration_is_actual_unverified_validation_not_generation(monkeypatch):
    state = configured_state(question="Recommend this ring under $1500")
    observed = []
    def validate(shared, case, **kwargs):
        observed.append(case)
        decision = ValidationDecision(route="incomplete_validation", approved=False, complete_validation=False,
            request_fingerprint=case.request_fingerprint, summary="Required evidence unavailable",
            revision_attempts=0, max_revision_attempts=3)
        return SimpleNamespace(decision=decision, customer_message=decision.summary)
    monkeypatch.setattr(module, "run_validation_agent", validate)
    result = instance()._validate(state)
    assert observed[0].mode.value == "complete"
    assert observed[0].pricing_request is None and not observed[0].catalog_requests
    assert result["result"].route == "clarification" and result["assembly"] is None
    assert not result["validation_decision"].approved


def test_binding_rejects_other_design_and_quote_request():
    state = configured_state()
    design, assembly = state["result"].design, state["assembly"]
    case = validation_case(state, design, assembly)
    decision = SimpleNamespace(request_fingerprint=case.request_fingerprint)
    assert validation_binding(state, design, assembly, decision)
    changed = design.model_copy(update={"metal": "rose-gold"})
    assert validation_binding(state, changed, assembly, decision) is None
    decision.request_fingerprint = "old-request"
    assert validation_binding(state, design, assembly, decision) is None


def test_decision_resets_in_node_and_at_checkpoint_entry():
    state = configured_state(validation_decision={"approved": True})
    item = instance()
    assert item._validate(state)["validation_decision"] is None
    item._graph = Mock()
    item._graph.invoke.side_effect = lambda inputs, **kwargs: inputs
    result = item.invoke("Generate preview", None, [], [])
    assert "validation_decision" in result and result["validation_decision"] is None


def test_both_specialists_citations_survive(monkeypatch):
    item = instance()
    item.component_lookup_tool = item.assembly_planner_tool = item.material_mapper_tool = object()
    db = {"answer": "Observed database answer", "sources": [{"kind": "database", "file_name": "Catalog"}]}
    rag = {"answer": "Observed guide answer", "sources": [{"kind": "text", "file_name": "Guide.pdf"}]}
    monkeypatch.setattr(module, "run_react_agent", lambda **kwargs: {"messages": [
        ToolMessage(content=module.json.dumps(db), name="consult_database_agent", tool_call_id="db"),
        ToolMessage(content=module.json.dumps(rag), name="consult_rag_agent", tool_call_id="rag"),
    ], "structured_response": module.InterpretationResult(route="clarification", clarification="Clarify")})
    result = item._react({"question": "Discuss a design", "trace": [], "inventory": [], "materials": [], "conversation_history": []})
    assert {x["file_name"] for x in result["result"].sources} == {"Catalog", "Guide.pdf"}


def test_database_no_query_error_returns_to_react_without_fabricated_evidence(monkeypatch):
    item = instance()
    item.component_lookup_tool = item.assembly_planner_tool = item.material_mapper_tool = object()
    monkeypatch.setattr(module, "answer_database_question", Mock(side_effect=RuntimeError(
        "Database ReAct agent did not query live database records.")))
    def runner(**kwargs):
        tool = next(t for t in kwargs["tools"] if getattr(t, "name", None) == "consult_database_agent")
        feedback = tool.invoke({"question": "What are the supported renderer counts?"})
        assert "No live database query evidence" in feedback
        assert "cross-field rules" in feedback
        return {"messages": [], "structured_response": module.InterpretationResult(
            route="clarification", clarification="A supported revision is needed.")}
    monkeypatch.setattr(module, "run_react_agent", runner)
    result = item._react({"question": "Change the number of diamonds to 5 while keeping everything else unchanged.",
                         "trace": [], "inventory": [], "materials": [], "conversation_history": []})
    assert result["result"].route == "clarification"
    assert not result["result"].sources and result["assembly"] is None
