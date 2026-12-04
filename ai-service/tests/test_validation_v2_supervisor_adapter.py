"""Mocked tests for the trusted shared-state supervisor adapter."""
from __future__ import annotations
import sys
from pathlib import Path
from unittest.mock import patch
import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agents.shared.state import AgentState  # noqa: E402
from agents.validation.agent import ValidationAgentOutput  # noqa: E402
from agents.validation import ValidationCase as PackageValidationCase  # noqa: E402
from agents.validation.schemas import DecisionRoute, TrustedValidationInputs, ValidationCase, ValidationDecision, ValidationMode  # noqa: E402
from agents.validation.supervisor_adapter import (  # noqa: E402
    complete_case_from_requirements_brief,
    focused_catalog_case_from_brief,
    focused_inventory_case_from_request,
    validate_supervisor_state,
)

class NoToolMockModel(BaseChatModel):
    @property
    def _llm_type(self) -> str: return "offline-validation-adapter-test"
    def bind_tools(self, tools, **kwargs): return self
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="No external evidence."))])

def _state(design=None):
    design = design or {"kind": "ring", "style": "plain", "metal": "silver"}
    trusted = TrustedValidationInputs(
        confirmed_configuration=design,
        field_provenance={"kind": "explicit", "style": "explicit", "metal": "explicit"},
        pricing_request={"design": design},
    )
    return AgentState(question="Validate this confirmed design.", result={"route": "configuration", "design": design}, trusted_validation_inputs=trusted)

def _decision(route=DecisionRoute.INCOMPLETE_VALIDATION, approved=False):
    case = ValidationCase(mode=ValidationMode.COMPLETE)
    return ValidationDecision(route=route, approved=approved, complete_validation=approved,
        request_fingerprint=case.request_fingerprint, summary="Required validation evidence is missing; approval is withheld.",
        revision_attempts=0, max_revision_attempts=3)

def test_adapter_constructs_complete_case_from_trusted_state_and_injects_providers():
    state=_state(); model=NoToolMockModel(); db=object(); pricing=object(); three_d=object()
    output=ValidationAgentOutput(decision=_decision(), customer_message="incomplete")
    with patch("agents.validation.supervisor_adapter.run_validation_agent", return_value=output) as invoke:
        adapted=validate_supervisor_state(state, model=model, database_provider=db, pricing_provider=pricing, three_d_provider=three_d)
    passed_state, case=invoke.call_args.args
    assert passed_state is state and isinstance(case, ValidationCase)
    assert case.mode == ValidationMode.COMPLETE
    assert case.three_d_configuration == state.trusted_validation_inputs.confirmed_configuration
    assert case.three_d_field_provenance == state.trusted_validation_inputs.field_provenance
    assert invoke.call_args.kwargs == {"model":model,"database_provider":db,"pricing_provider":pricing,"three_d_provider":three_d}
    assert not adapted.decision.approved and adapted.result["route"] == "clarification"

def test_missing_trusted_inputs_returns_incomplete_without_running_agent():
    with patch("agents.validation.supervisor_adapter.run_validation_agent") as invoke:
        result=validate_supervisor_state(AgentState(question="Validate."), model=NoToolMockModel())
    invoke.assert_not_called()
    assert result.decision.route == DecisionRoute.INCOMPLETE_VALIDATION and not result.decision.approved

def test_mismatched_specialist_design_cannot_reach_validation_agent():
    state=_state(); state.result={"route":"configuration","design":{"kind":"different"}}
    with patch("agents.validation.supervisor_adapter.run_validation_agent") as invoke:
        result=validate_supervisor_state(state, model=NoToolMockModel())
    invoke.assert_not_called()
    assert result.decision.route == DecisionRoute.INCOMPLETE_VALIDATION and not result.decision.approved

def test_missing_shared_model_is_technical_error():
    result=validate_supervisor_state(_state(), model=None)
    assert result.decision.route == DecisionRoute.TECHNICAL_ERROR and not result.decision.approved

def test_package_level_exports_remain_available():
    assert PackageValidationCase is ValidationCase

def test_untrusted_state_shape_is_rejected():
    with pytest.raises(TypeError, match="shared AgentState"):
        validate_supervisor_state({"question":"not typed"}, model=NoToolMockModel())

def test_result_remains_output_guard_compatible():
    from agents.guards.output_guard import sanitize_text
    result=validate_supervisor_state(AgentState(question="No trusted case."), model=NoToolMockModel())
    assert result.result["route"] == "clarification"
    assert result.result["clarification"] == result.decision.summary
    assert {"route", "clarification", "missing_fields"}.issubset(result.result)
    assert sanitize_text(result.result["clarification"]) == result.decision.summary


def test_focused_catalog_case_maps_only_currently_stated_supported_brief_fields():
    brief = {"preferences": [
        {"field": "metal", "value": "14K gold", "intent": "required"},
        {"field": "stone", "value": "diamond", "intent": "preferred"},
        {"field": "style", "value": "solitaire", "intent": "required"},
        {"field": "stone_color", "value": "pink", "intent": "required"},
        {"field": "charm", "value": "heart", "intent": "required"},
    ]}
    case = focused_catalog_case_from_brief(
        "I want 14K gold with a pink diamond.", brief,
    )
    assert case is not None and case.mode == ValidationMode.FOCUSED
    assert case.catalog_requests == [
        {"component_type": "material", "requested_attributes": {"metal": "14K gold"}},
        {"component_type": "stone", "requested_attributes": {"gem": "diamond", "color": "pink"}},
    ]
    assert not case.inventory_request and not case.pricing_request
    assert case.three_d_configuration is None and not case.expected_assembly_components


def test_focused_catalog_case_does_not_reuse_stale_preferences_or_infer_mappings():
    brief = {"preferences": [
        {"field": "stone", "value": "diamond", "intent": "required"},
        {"field": "metal", "value": "14K gold", "intent": "required"},
        {"field": "stone", "value": "ruby", "intent": "excluded"},
    ]}
    assert focused_catalog_case_from_brief("Can you help with my ring?", brief) is None
    assert focused_catalog_case_from_brief("I want a diamond ring.", brief).catalog_requests == [
        {"component_type": "stone", "requested_attributes": {"gem": "diamond"}},
    ]


def test_conflicting_current_catalog_preferences_require_clarification_without_case():
    brief = {"preferences": [
        {"field": "stone", "value": "diamond", "intent": "required"},
        {"field": "stone", "value": "ruby", "intent": "required"},
    ]}
    assert focused_catalog_case_from_brief("I want diamond and ruby.", brief) is None


@pytest.mark.parametrize(("question", "quantity"), [
    ("I want a round ruby ring with 500 rubies. Validate whether there is enough inventory for my design.", 500),
    ("Validate inventory: I need one round ruby.", 1),
])
def test_explicit_inventory_request_builds_focused_catalog_and_stock_case(question, quantity):
    case = focused_inventory_case_from_request(question)
    assert case is not None and case.mode == ValidationMode.FOCUSED
    assert case.catalog_requests == [{
        "component_type": "stone",
        "requested_attributes": {"gem": "ruby", "cut": "round"},
    }]
    component = case.inventory_request.components[0]
    assert component.component_type == "stone"
    assert component.component_id is None
    assert component.quantity == quantity


def test_inventory_case_does_not_guess_component_or_quantity():
    assert focused_inventory_case_from_request("Check whether inventory is enough.") is None
    assert focused_inventory_case_from_request(
        "Check inventory for round ruby; I did not specify a quantity."
    ).inventory_request.components[0].quantity is None


@pytest.mark.parametrize("route", ["database", "requirements"])
def test_website_graph_routes_explicit_inventory_request_through_v2(route):
    from agents.jewelry_3d.agent import ConfigurationAgent, InterpretationResult
    from agents.validation.schemas import CheckName, CheckResult, CheckStatus

    agent = object.__new__(ConfigurationAgent)
    agent.model = NoToolMockModel()
    agent.database_evidence_provider = object()
    agent.pricing_evidence_provider = None
    agent.three_d_evidence_provider = None
    state = {
        "question": "I want 500 round rubies. Validate whether there is enough inventory.",
        "requirements_brief": None,
        "result": InterpretationResult(route=route, answer="Specialist response."),
        "trace": [],
    }
    case = focused_inventory_case_from_request(state["question"])
    decision = _decision(DecisionRoute.REVISION_REQUIRED, False).model_copy(update={
        "complete_validation": False,
        "check_results": [
            CheckResult(check=CheckName.CATALOG, status=CheckStatus.PASSED),
            CheckResult(check=CheckName.INVENTORY, status=CheckStatus.FAILED),
        ],
    })
    output = ValidationAgentOutput(decision=decision, customer_message="Inventory check failed.")
    with patch("agents.jewelry_3d.agent.run_validation_agent", return_value=output) as invoke:
        result = agent._validate(state)
    invoke.assert_called_once()
    _, actual_case = invoke.call_args.args
    assert actual_case == case
    assert invoke.call_args.kwargs == {
        "model": agent.model, "database_provider": agent.database_evidence_provider,
    }
    assert result["validation_decision"].route == DecisionRoute.REVISION_REQUIRED
    assert not result["validation_decision"].approved
    assert result["trace"][-1]["stage"] == "validation_v2.focused_inventory"
    assert "focused inventory check" in result["result"].clarification


def test_non_inventory_database_question_does_not_invoke_validation_v2():
    from agents.jewelry_3d.agent import ConfigurationAgent, InterpretationResult

    agent = object.__new__(ConfigurationAgent)
    agent.model = NoToolMockModel()
    agent.database_evidence_provider = object()
    state = {
        "question": "What materials are listed in the catalog?",
        "result": InterpretationResult(route="database", answer="Materials found."),
    }
    with patch("agents.jewelry_3d.agent.run_validation_agent") as invoke:
        result = agent._validate(state)
    invoke.assert_not_called()
    assert result["result"].answer == "Materials found."


@pytest.mark.parametrize(("requested", "available", "expected_status"), [
    (1, 71, "passed"),
    (500, 71, "failed"),
])
def test_v2_resolves_catalog_then_deterministically_compares_live_stock(requested, available, expected_status):
    from datetime import datetime, timezone
    from agents.validation.contracts import CatalogCandidate, DatabaseComponentEvidence, DatabaseEvidence
    from agents.validation.orchestrator import orchestrate_validation

    class EvidenceProvider:
        def catalog_candidates(self, request):
            return DatabaseEvidence(
                evidence_id="test-catalog-evidence",
                request_fingerprint=request.request_fingerprint,
                observed_at=datetime.now(timezone.utc),
                is_authoritative=True,
                is_current=True,
                operation="catalog",
                query_status="succeeded",
                result_complete=True,
                catalog_candidates=[CatalogCandidate(
                    component_id="TEST-STONE", component_type="stone",
                    attributes={"gem": "ruby", "cut": "round"},
                )],
            )

        def inventory_snapshot(self, request):
            component = request.components[0]
            return DatabaseEvidence(
                evidence_id="test-inventory-evidence",
                request_fingerprint=request.request_fingerprint,
                observed_at=datetime.now(timezone.utc),
                is_authoritative=True,
                is_current=True,
                operation="inventory",
                query_status="succeeded",
                result_complete=True,
                components=[DatabaseComponentEvidence(
                    component_id=component.component_id,
                    component_type=component.component_type,
                    requested_quantity=component.quantity,
                    available_quantity=available,
                )],
            )

    case = focused_inventory_case_from_request(
        f"I want {requested} round rubies. Validate whether there is enough inventory."
    )
    decision = orchestrate_validation(case, database_provider=EvidenceProvider())
    checks = {result.check.value: result for result in decision.check_results}
    assert checks["catalog"].catalog_matches[0].selected_component_id == "TEST-STONE"
    assert checks["inventory"].inventory_components[0].requested_quantity == requested
    assert checks["inventory"].inventory_components[0].available_quantity == available
    assert checks["inventory"].status.value == expected_status
    assert not decision.approved


def test_website_graph_invokes_v2_for_supported_focused_catalog_case_without_approval():
    from agents.jewelry_3d.agent import ConfigurationAgent, InterpretationResult
    from agents.validation.schemas import CheckName, CheckResult, CheckStatus

    agent = object.__new__(ConfigurationAgent)
    agent.model = NoToolMockModel()
    agent.database_evidence_provider = object()
    agent.pricing_evidence_provider = None
    agent.three_d_evidence_provider = None
    state = {
        "question": "I want a diamond ring.",
        "requirements_brief": {"preferences": [
            {"field": "stone", "value": "diamond", "intent": "required"},
        ]},
        "result": InterpretationResult(route="requirements", answer="Brief updated."),
        "trace": [],
    }
    decision = _decision(DecisionRoute.FOCUSED_CHECK_PASSED, False).model_copy(update={
        "complete_validation": False,
        "check_results": [CheckResult(check=CheckName.CATALOG, status=CheckStatus.PASSED)],
    })
    output = ValidationAgentOutput(decision=decision, customer_message="Focused catalog check passed.")
    with patch("agents.jewelry_3d.agent.run_validation_agent", return_value=output) as invoke:
        result = agent._validate(state)
    _, case = invoke.call_args.args
    assert case.mode == ValidationMode.FOCUSED
    assert [item["component_type"] for item in case.catalog_requests] == ["stone"]
    assert invoke.call_args.kwargs == {"model": agent.model, "database_provider": agent.database_evidence_provider}
    assert result["validation_decision"].route == DecisionRoute.FOCUSED_CHECK_PASSED
    assert not result["validation_decision"].approved
    assert "not been fully validated or approved" in result["result"].answer


def test_focused_catalog_technical_error_is_not_reported_as_full_design_failure():
    from agents.jewelry_3d.agent import ConfigurationAgent, InterpretationResult

    agent = object.__new__(ConfigurationAgent)
    agent.model = NoToolMockModel()
    agent.database_evidence_provider = object()
    state = {
        "question": "I want a diamond ring.",
        "requirements_brief": {"preferences": [
            {"field": "stone", "value": "diamond", "intent": "required"},
        ]},
        "result": InterpretationResult(route="requirements", answer="Brief updated."),
        "trace": [],
    }
    decision = _decision(DecisionRoute.TECHNICAL_ERROR, False)
    output = ValidationAgentOutput(decision=decision, customer_message=decision.summary)
    with patch("agents.jewelry_3d.agent.run_validation_agent", return_value=output):
        result = agent._validate(state)
    assert "focused catalog check could not be completed" in result["result"].answer
    assert "design validity could not be determined" not in result["result"].answer
    assert not result["validation_decision"].approved


def test_complete_brief_handoff_keeps_exact_catalog_attributes_and_quantity_unresolved_id():
    brief = {"status": "ready", "preferences": [
        {"field": "jewelry_type", "value": "ring", "intent": "required"},
        {"field": "style", "value": "Celeste Solitaire", "intent": "required"},
        {"field": "metal", "value": "14K Gold", "intent": "required"},
        {"field": "stone", "value": "ruby", "intent": "required"},
        {"field": "cut", "value": "round", "intent": "preferred"},
        {"field": "measurement", "value": "16 mm inner diameter", "intent": "required", "amount": 16, "unit": "mm"},
        {"field": "stone_count", "value": "1", "intent": "required"},
    ]}
    case = complete_case_from_requirements_brief(brief)
    assert case is not None and case.mode == ValidationMode.COMPLETE
    assert case.catalog_requests == [
        {"component_type": "material", "requested_attributes": {"metal": "14K Gold"}},
        {"component_type": "stone", "requested_attributes": {"gem": "ruby", "cut": "round"}},
    ]
    assert case.inventory_request.components[0].component_id is None
    assert case.inventory_request.components[0].quantity == 1
    assert case.pricing_request is None
    assert case.three_d_configuration is None
    assert case.approved_adaptation_mappings == []


def test_missing_trusted_inputs_names_each_unavailable_required_check():
    result = validate_supervisor_state(AgentState(question="Validate this design."), model=NoToolMockModel())
    assert result.decision.route == DecisionRoute.INCOMPLETE_VALIDATION
    assert not result.decision.approved
    assert {item.check.value for item in result.decision.check_results} == {
        "catalog", "inventory", "compatibility", "adaptation", "price",
    }
    assert "inventory" in result.decision.summary
    assert "currency" in result.decision.summary


def test_website_graph_runs_complete_v2_case_from_saved_brief_but_withholds_approval():
    from agents.jewelry_3d.agent import ConfigurationAgent, InterpretationResult
    from agents.validation.schemas import CheckName, CheckResult, CheckStatus

    agent = object.__new__(ConfigurationAgent)
    agent.model = NoToolMockModel()
    agent.database_evidence_provider = object()
    agent.pricing_evidence_provider = None
    agent.three_d_evidence_provider = None
    brief = {"preferences": [
        {"field": "metal", "value": "14K Gold", "intent": "required"},
        {"field": "stone", "value": "ruby", "intent": "required"},
        {"field": "stone_count", "value": "1", "intent": "required"},
    ]}
    state = {
        "question": "Generate the design and run complete inventory, compatibility and price validation.",
        "requirements_brief": brief,
        "result": InterpretationResult(route="clarification", clarification="3D configuration needs mapping confirmation."),
        "trace": [],
    }
    decision = _decision(DecisionRoute.INCOMPLETE_VALIDATION, False).model_copy(update={
        "complete_validation": False,
        "check_results": [
            CheckResult(check=CheckName.CATALOG, status=CheckStatus.PASSED, message="matched"),
            CheckResult(check=CheckName.INVENTORY, status=CheckStatus.PASSED, message="available"),
            CheckResult(check=CheckName.COMPATIBILITY, status=CheckStatus.SKIPPED, message="mapping absent"),
            CheckResult(check=CheckName.ADAPTATION, status=CheckStatus.SKIPPED, message="mapping absent"),
            CheckResult(check=CheckName.PRICE, status=CheckStatus.SKIPPED, message="currency absent"),
        ],
    })
    output = ValidationAgentOutput(decision=decision, customer_message=decision.summary)
    with patch("agents.jewelry_3d.agent.run_validation_agent", return_value=output) as invoke:
        result = agent._validate(state)
    _, case = invoke.call_args.args
    assert case.mode == ValidationMode.COMPLETE
    assert case.inventory_request.components[0].quantity == 1
    assert result["validation_decision"].route == DecisionRoute.INCOMPLETE_VALIDATION
    assert not result["validation_decision"].approved
    assert "Catalog" in result["result"].clarification
    assert "Inventory" in result["result"].clarification
    assert "Price" in result["result"].clarification


def test_modified_integration_modules_parse_without_optional_database_drivers():
    import ast
    source=Path(__file__).resolve().parents[1] / "src" / "agents"
    for relative in (
        Path("db_agent/agent.py"), Path("jewelry_3d/agent.py"),
        Path("jewelry_3d/evidence.py"), Path("shared/state.py"),
        Path("validation/supervisor_adapter.py"), Path("validation/schemas.py"),
    ):
        ast.parse((source / relative).read_text(encoding="utf-8"), filename=str(relative))


def test_complete_validation_handoff_is_not_short_circuited_by_missing_3d_assembly():
    from agents.jewelry_3d.agent import ConfigurationAgent, InterpretationResult
    from agents.validation.schemas import CheckName, CheckResult, CheckStatus

    agent = object.__new__(ConfigurationAgent)
    agent.model = NoToolMockModel()
    agent.database_evidence_provider = object()
    agent.pricing_evidence_provider = None
    agent.three_d_evidence_provider = None
    state = {
        "question": "Please generate 3D and complete inventory, compatibility and price validation.",
        "requirements_brief": {"preferences": [
            {"field": "metal", "value": "14K Gold", "intent": "required"},
            {"field": "stone", "value": "ruby", "intent": "required"},
            {"field": "stone_count", "value": "1", "intent": "required"},
        ]},
        "result": InterpretationResult(route="configuration", answer="", design=None),
        "assembly": None,
        "trace": [],
    }
    decision = _decision(DecisionRoute.INCOMPLETE_VALIDATION, False).model_copy(update={
        "complete_validation": False,
        "check_results": [
            CheckResult(check=CheckName.CATALOG, status=CheckStatus.PASSED, message="catalog checked"),
            CheckResult(check=CheckName.INVENTORY, status=CheckStatus.PASSED, message="inventory checked"),
            CheckResult(check=CheckName.COMPATIBILITY, status=CheckStatus.SKIPPED, message="configuration missing"),
            CheckResult(check=CheckName.ADAPTATION, status=CheckStatus.SKIPPED, message="mapping missing"),
            CheckResult(check=CheckName.PRICE, status=CheckStatus.SKIPPED, message="currency missing"),
        ],
    })
    output = ValidationAgentOutput(decision=decision, customer_message=decision.summary)
    with patch("agents.jewelry_3d.agent.run_validation_agent", return_value=output) as invoke:
        result = agent._validate(state)
    invoke.assert_called_once()
    assert result["validation_decision"].route == DecisionRoute.INCOMPLETE_VALIDATION
    assert not result["validation_decision"].approved
    assert "Compatibility - skipped" in result["result"].clarification
    assert "Price - skipped" in result["result"].clarification
