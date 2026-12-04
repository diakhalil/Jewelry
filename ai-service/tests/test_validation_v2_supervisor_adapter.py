"""Mocked tests for the package-local supervisor adapter."""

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
from agents.validation.schemas import (  # noqa: E402
    DecisionRoute,
    ValidationCase,
    ValidationDecision,
    ValidationMode,
)
from agents.validation.supervisor_adapter import validate_supervisor_state  # noqa: E402


class NoToolMockModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "offline-validation-adapter-test"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="No external evidence."))])


def _focused_decision() -> ValidationDecision:
    return ValidationDecision(
        route=DecisionRoute.FOCUSED_CHECK_PASSED,
        approved=False,
        complete_validation=False,
        request_fingerprint="f" * 64,
        summary="The requested focused check passed; full design validation has not been completed.",
        revision_attempts=0,
        max_revision_attempts=3,
    )


def _approved_decision() -> ValidationDecision:
    return ValidationDecision(
        route=DecisionRoute.APPROVED,
        approved=True,
        complete_validation=True,
        request_fingerprint="a" * 64,
        summary="All required checks passed.",
        revision_attempts=0,
        max_revision_attempts=3,
    )


def test_adapter_passes_shared_state_case_model_and_providers():
    state = AgentState(question="Check this design.")
    case = ValidationCase(mode=ValidationMode.FOCUSED)
    model = NoToolMockModel()
    db_provider = object()
    pricing_provider = object()
    three_d_provider = object()
    output = ValidationAgentOutput(decision=_focused_decision(), customer_message="focused")

    with patch("agents.validation.supervisor_adapter.run_validation_agent", return_value=output) as invoke:
        adapted = validate_supervisor_state(
            state,
            validation_case=case,
            model=model,
            database_provider=db_provider,
            pricing_provider=pricing_provider,
            three_d_provider=three_d_provider,
        )

    assert invoke.call_args.args == (state, case)
    assert invoke.call_args.kwargs == {
        "model": model,
        "database_provider": db_provider,
        "pricing_provider": pricing_provider,
        "three_d_provider": three_d_provider,
    }
    assert adapted.decision.route == DecisionRoute.FOCUSED_CHECK_PASSED
    assert adapted.decision.approved is False
    assert adapted.result["route"] == "clarification"


def test_incomplete_full_case_cannot_approve_and_maps_to_graph_clarification():
    state = AgentState(question="Validate this design.", result={
        "route": "configuration",
        "design": {"kind": "ring"},
    })
    case = ValidationCase(
        mode=ValidationMode.COMPLETE,
        three_d_configuration={"kind": "ring"},
    )
    output = validate_supervisor_state(state, validation_case=case, model=NoToolMockModel())

    assert not output.decision.approved
    assert output.decision.route in {DecisionRoute.TECHNICAL_ERROR, DecisionRoute.INCOMPLETE_VALIDATION}
    assert output.result["route"] == "clarification"
    assert output.result["clarification"] == output.decision.summary


def test_unbound_approval_is_rejected_at_graph_adapter_boundary():
    state = AgentState(question="Validate design.", result={
        "route": "configuration",
        "design": {"kind": "ring"},
    })
    case = ValidationCase(
        mode=ValidationMode.COMPLETE,
        pricing_request={"design": {"kind": "different-ring"}},
    )
    mocked = ValidationAgentOutput(decision=_approved_decision(), customer_message="approved")
    with patch("agents.validation.supervisor_adapter.run_validation_agent", return_value=mocked):
        with pytest.raises(ValueError, match="same structured design input"):
            validate_supervisor_state(state, validation_case=case, model=NoToolMockModel())


@pytest.mark.parametrize("state,case,model,error", [
    ({"question": "not typed"}, ValidationCase(mode=ValidationMode.FOCUSED), NoToolMockModel(), TypeError),
    (AgentState(question="test"), {"mode": "complete"}, NoToolMockModel(), TypeError),
    (AgentState(question="test"), ValidationCase(mode=ValidationMode.FOCUSED), None, ValueError),
])
def test_adapter_rejects_untrusted_or_missing_boundary_inputs(state, case, model, error):
    with pytest.raises(error):
        validate_supervisor_state(state, validation_case=case, model=model)
