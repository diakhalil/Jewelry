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


def test_unsupported_halo_style_is_not_accepted_for_pending_sapphire_ring():
    current = {
        "kind": "ring", "gem": "sapphire", "metal": "gold", "ring_size": 6,
        "pending_3d_field": "style",
    }
    result = module._pending_style_clarification(
        "halo", current, module.load_manifest()
    )

    assert result is not None
    assert result.route == "clarification"
    assert result.missing_fields == ["style"]
    assert result.draft == current
    assert "isn't supported" in result.clarification
    assert "sapphire" in result.clarification


def test_rejected_solitaire_is_not_returned_as_an_alternative():
    current = {
        "kind": "ring", "gem": "sapphire", "metal": "gold", "ring_size": 6,
        "pending_3d_field": "style",
    }
    result = module._pending_style_clarification(
        "I don't want solitaire, give me other options", current, module.load_manifest(),
        history=[{"role": "user", "content": "I don't want solitaire, give me other options"}],
    )

    assert result is not None
    assert "solitaire" not in result.options
    assert "already ruled out" in result.clarification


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


def test_ring_size_question_survives_rewording_and_invalid_followup(monkeypatch):
    model_result = module.InterpretationResult(route="clarification", missing_fields=["ring_size"],
        draft={"kind": "ring", "style": "solitaire", "metal": "gold", "gem": "sapphire"},
        clarification="Please provide your ring size.")
    runner = Mock(return_value={"messages": [], "structured_response": model_result})
    monkeypatch.setattr(module, "run_react_agent", runner)
    item = instance()
    item.component_lookup_tool = item.assembly_planner_tool = item.material_mapper_tool = object()
    state = configured_state(question="Generate a gold sapphire ring", conversation_history=[])
    first_turn = item._react(state)["result"]
    assert first_turn.clarification == module.RING_SIZE_QUESTION
    assert first_turn.draft["awaiting_ring_size"] and first_turn.draft["ring_size"] is None
    rejected = item._react({**state, "question": "8.25", "current_design": first_turn.draft})
    assert rejected["result"].clarification == module.RING_SIZE_QUESTION
    assert rejected["result"].draft == first_turn.draft and rejected["assembly"] is None
    runner.assert_called_once()
    item._react({**state, "question": "8.5", "current_design": first_turn.draft})
    assert "Confirmed US ring size from this turn: 8.5" in runner.call_args.kwargs["user_message"].content


def test_tennis_revision_keeps_unresolved_choices_until_confirmation(monkeypatch):
    state = configured_state(conversation_history=[])
    previous = state["result"].design.model_dump()
    revised = {**previous, "diamond_color": "blue", "stone_count": 28}
    runner = Mock(side_effect=[
        {"structured_response": module.InterpretationResult(route="clarification",
            draft={"diamond_color": None, "stone_count": None}, missing_fields=["diamond_color", "stone_count"],
            options=["Pink", "Blue"], clarification="Which shade?")},
        {"structured_response": module.InterpretationResult(route="clarification",
            draft=revised, options=["Generate it"], clarification="Proceed?")},
    ])
    monkeypatch.setattr(module, "run_react_agent", runner)
    item = instance()
    item.component_lookup_tool = item.assembly_planner_tool = item.material_mapper_tool = object()
    pending = item._react({**state, "current_design": previous})
    assert pending["assembly"] is None and pending["result"].options == ["Pink", "Blue"]
    draft = pending["result"].draft
    assert draft["diamond_color"] is None and draft["stone_count"] is None
    assert draft["pending_3d_field"] == "diamond_color" and draft["ring_size"] == previous["ring_size"]
    confirmation = item._react({**state, "current_design": draft})
    assert confirmation["assembly"] is None and confirmation["result"].design is None
    assert confirmation["result"].draft == {**revised, "awaiting_confirmation": True}
    assert confirmation["result"].clarification.endswith("US size 7. Shall I generate it?")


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


@pytest.mark.parametrize("context", [
    {"question": "Recommend this ring under $1500"},
    {"question": "Generate it", "requirements_brief": {"preferences": [
        {"field": "budget_max", "value": "413 USD", "amount": 413, "unit": "USD"},
    ]}},
])
def test_missing_configuration_is_actual_unverified_validation_not_generation(monkeypatch, context):
    state = configured_state(**context)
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


def test_saved_budget_retains_brief_evidence_and_does_not_quote_a_changed_design():
    state = configured_state(question="Generate it", requirements_brief={"preferences": [
        {"field": "metal", "value": "14K Gold", "intent": "required"},
        {"field": "stone", "value": "diamond", "intent": "required"},
        {"field": "stone_count", "value": "12", "intent": "required"},
        {"field": "budget_max", "value": "413 USD", "amount": 413, "unit": "USD", "intent": "required"},
    ]})
    design, assembly = state["result"].design, state["assembly"]
    state["current_design"] = {**design.model_dump(), "ring_size": 8}
    case = validation_case(state, design, assembly)
    assert case.inventory_request.components[0].quantity == 12
    assert case.inventory_request.components[0].component_id is None
    assert {item["component_type"] for item in case.catalog_requests} == {"material", "stone"}
    assert case.pricing_request is None and not case.three_d_field_provenance

    state["current_design"] = design.model_dump()
    case = validation_case(state, design, assembly)
    assert case.pricing_request == {"design": design.model_dump(), "budget": 413, "budget_currency": "USD"}
    assert validation_binding(state, design, assembly, SimpleNamespace(request_fingerprint=case.request_fingerprint))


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
    result = item._react({"question": "Recommend a design with cited guidance", "trace": [], "inventory": [], "materials": [], "conversation_history": []})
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
    result = item._react({"question": "Recommend a catalog design with a supported count.",
                         "trace": [], "inventory": [], "materials": [], "conversation_history": []})
    assert result["result"].route == "clarification"
    assert not result["result"].sources and result["assembly"] is None


def test_preview_appearance_uses_no_catalog_tool_or_commercial_narrative(monkeypatch):
    item = instance()
    item.component_lookup_tool = item.assembly_planner_tool = item.material_mapper_tool = object()
    design = module.CandidateJewelryDesign(kind="ring", style="tennis", metal="rose-gold", gem="diamond",
                                          diamond_color="blue", stone_count=16, ring_size=7)
    def runner(**kwargs):
        assert "consult_database_agent" not in [getattr(tool, "name", None) for tool in kwargs["tools"]]
        return {"messages": [], "structured_response": module.InterpretationResult(
            route="configuration", design=design, answer="Unsupported commercial stock assertion")}
    monkeypatch.setattr(module, "run_react_agent", runner)
    result = item._react({"question": "Change the metal to rose gold and the diamonds to blue. Keep everything else unchanged.",
        "current_design": {**design.model_dump(), "metal": "gold", "diamond_color": "white"},
        "trace": [], "inventory": [], "materials": [], "conversation_history": []})
    assert result["result"].design == design
    assert result["result"].answer is None


@pytest.mark.parametrize("quantity,enough", [(91, True), (16, True), (15, False), (0, False)])
def test_existing_commercial_quantity_comparison_is_deterministic(quantity, enough):
    # Regression inputs, not claims about current database stock.
    from agents.validation.inventory import validate_inventory_evidence
    from agents.validation.schemas import RequestedComponent, CheckName
    from validation_v2_fixtures import inventory_case, inventory_evidence, decision_request
    case = inventory_case(components=[RequestedComponent(component_type="stone", component_id="S-1", quantity=16)])
    result = validate_inventory_evidence(case.inventory_request, inventory_evidence(case, available=quantity, request_quantity=16),
                                         decision_request(case, CheckName.INVENTORY))
    assert (result.status.value == "passed") is enough


def test_invalid_count_preserves_valid_design_and_validates_llm_alternatives(monkeypatch):
    item = instance()
    item.component_lookup_tool = item.assembly_planner_tool = item.material_mapper_tool = object()
    current = configured_state()["result"].design.model_copy(update={
        "stone_count": 16, "metal": "rose-gold", "diamond_color": "blue"}).model_dump()
    monkeypatch.setattr(module, "run_react_agent", lambda **kwargs: {"messages": [],
        "structured_response": module.InterpretationResult(route="clarification",
            draft={"stone_count": 5}, clarification="Choose a supported count.",
            count_options=[5, 8, 16, 24, 33])})
    result = item._react({"question": "Change the number of diamonds to 5. Keep everything else unchanged.",
        "current_design": current, "trace": [], "inventory": [], "materials": [], "conversation_history": []})
    assert result["result"].draft["stone_count"] == 16
    assert result["result"].draft["_pending_design_changes"] == {"stone_count": 5}
    assert result["result"].options == ["8", "16", "24"]
    for key in ("metal", "gem", "diamond_color", "ring_size", "style"):
        assert result["result"].draft[key] == current[key]
    assert result["assembly"] is None


@pytest.mark.parametrize("color", module.CandidateJewelryDesign.model_fields["diamond_color"].annotation.__args__[0].__args__)
def test_explicit_supported_color_matches_actual_material(color):
    state = configured_state()
    design = state["result"].design.model_copy(update={"diamond_color": color})
    state["result"] = module.InterpretationResult(route="configuration", design=design,
                                                 requested_gemstone_color=color)
    state["assembly"] = module.plan_assembly(design.model_dump(), module.lookup_components(design.model_dump()))
    result = instance()._validate(state)
    assert result["result"].route == "configuration"
    assert result["assembly"].gemstone_material == module._appearance_materials(design)[1]


def test_pink_request_cannot_succeed_with_fixed_blue_sapphire():
    design = module.CandidateJewelryDesign(kind="ring", style="solitaire", metal="rose-gold",
                                           gem="sapphire", ring_size=7, stone_count=1)
    state = configured_state(result=module.InterpretationResult(route="configuration", design=design,
        requested_gemstone_color="pink"), assembly=module.plan_assembly(
            design.model_dump(), module.lookup_components(design.model_dump())))
    result = instance()._validate(state)
    assert result["result"].route == "clarification" and result["assembly"] is None


def test_recovery_replaces_rejected_count_and_retains_appearance(monkeypatch):
    item = instance()
    item.component_lookup_tool = item.assembly_planner_tool = item.material_mapper_tool = object()
    design = configured_state()["result"].design.model_copy(update={
        "stone_count": 24, "metal": "rose-gold", "diamond_color": "blue"})
    current = {**design.model_dump(), "stone_count": 16, "_pending_design_changes": {"stone_count": 5}}
    monkeypatch.setattr(module, "run_react_agent", lambda **kwargs: {"messages": [],
        "structured_response": module.InterpretationResult(route="configuration", design=design)})
    result = item._react({"question": "Use 24 diamonds instead. Keep everything else unchanged.",
        "current_design": current, "trace": [], "inventory": [], "materials": [], "conversation_history": []})
    assert result["result"].design == design
    assert "_pending_design_changes" not in result["result"].design.model_dump()


@pytest.mark.parametrize("gem", ["sapphire", "ruby", "emerald"])
def test_native_fixed_color_materials_remain_supported(gem):
    design = module.CandidateJewelryDesign(kind="ring", style="solitaire", metal="rose-gold", gem=gem,
                                          ring_size=7, stone_count=1)
    state = configured_state(inventory=[{"gem": gem, "qty": 1}],
        result=module.InterpretationResult(route="configuration", design=design),
        assembly=module.plan_assembly(design.model_dump(), module.lookup_components(design.model_dump())))
    result = instance()._validate(state)
    assert result["result"].route == "configuration"
    assert result["assembly"].gemstone_material == module._appearance_materials(design)[1]


def test_actual_validation_agent_with_missing_commercial_evidence_withholds_approval(monkeypatch):
    from agents.validation import agent as validation_module
    observed = []
    def select_actual_validation_tool(**kwargs):
        tool = next(tool for tool in kwargs["tools"] if tool.name == "run_unified_validation")
        observed.append(tool.invoke({}))
        return {"messages": []}
    # Only model selection is mocked; the existing agent, tools and checks execute.
    monkeypatch.setattr(validation_module, "run_react_agent", select_actual_validation_tool)
    result = instance()._validate(configured_state(question="Generate this ring under $1500"))
    assert observed and result["validation_decision"] is not None
    assert not result["validation_decision"].approved
    assert result["result"].route == "clarification" and result["assembly"] is None
    checks = {check.check.value: check.status.value for check in result["validation_decision"].check_results}
    assert all(checks.get(name) != "passed" for name in ("catalog", "inventory", "adaptation", "price"))
