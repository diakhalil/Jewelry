"""Package-local bridge from shared supervisor state to Validation Agent V2.

The caller must provide a ValidationCase assembled from trusted, confirmed
application inputs. This adapter never derives customer choices from prose or
AgentState and never selects evidence providers itself.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from ..shared.state import AgentState
from .agent import run_validation_agent
from .providers import DatabaseEvidenceProvider, PricingEvidenceProvider, ThreeDEvidenceProvider
from .schemas import DecisionRoute, ValidationCase, ValidationDecision


class SupervisorValidationOutput(BaseModel):
    """Decision plus an InterpretationResult-compatible payload for graph use.

    The current shared AgentState has no validation-decision channel. Callers
    can use ``result`` for its existing output channel and retain ``decision``
    at the node boundary; persisting the decision in graph state requires a
    separately approved shared-state field.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    decision: ValidationDecision
    result: dict[str, Any]


def _model_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        rendered = dump(mode="python")
        if isinstance(rendered, dict):
            return rendered
    return {}


def _graph_result(state: AgentState, decision: ValidationDecision) -> dict[str, Any]:
    """Keep the existing graph result shape and prevent unsupported approval claims."""
    existing = _model_mapping(state.result)
    prior_route = existing.get("route")
    existing["sources"] = existing.get("sources", [])
    existing["tool_calls"] = []

    if decision.approved:
        # Full approval may only decorate an existing structured design result.
        if prior_route == "configuration" and existing.get("design") is not None:
            existing.update(answer=decision.summary, clarification=None)
            return existing
        return {
            "route": "clarification",
            "clarification": "Validation completed, but no structured design result is available to return.",
            "missing_fields": ["structured_design_result"],
        }

    if decision.route == DecisionRoute.FOCUSED_CHECK_PASSED:
        if prior_route == "configuration" and existing.get("design") is not None:
            existing.update(answer=decision.summary, clarification=None)
            return existing
        return {"route": "clarification", "clarification": decision.summary}

    return {
        "route": "clarification",
        "clarification": decision.summary,
        "missing_fields": sorted({
            result.check.value
            for result in decision.check_results
            if result.status.value in {"skipped", "technical_error", "clarification_required"}
        }),
    }


def validate_supervisor_state(
    state: AgentState,
    *,
    validation_case: ValidationCase,
    model: Any,
    database_provider: DatabaseEvidenceProvider | None = None,
    pricing_provider: PricingEvidenceProvider | None = None,
    three_d_provider: ThreeDEvidenceProvider | None = None,
) -> SupervisorValidationOutput:
    """Invoke the shared Validation Agent using an explicitly trusted case.

    ``validation_case`` must be built by server-side application code from
    confirmed inputs, field provenance, and approved mappings. Passing an
    incomplete case is safe: deterministic policy withholds approval.
    """
    if not isinstance(state, AgentState):
        raise TypeError("state must be the shared AgentState")
    if not isinstance(validation_case, ValidationCase):
        raise TypeError("validation_case must be a trusted typed ValidationCase")
    if model is None:
        raise ValueError("the configured shared model is required")

    output = run_validation_agent(
        state,
        validation_case,
        model=model,
        database_provider=database_provider,
        pricing_provider=pricing_provider,
        three_d_provider=three_d_provider,
    )
    if output.decision.approved:
        state_result = _model_mapping(state.result)
        state_design = _model_mapping(state_result.get("design"))
        pricing_request = validation_case.pricing_request or {}
        case_design = pricing_request.get("design")
        if (
            state_result.get("route") != "configuration"
            or not state_design
            or not isinstance(case_design, dict)
            or state_design != case_design
        ):
            raise ValueError(
                "An approval cannot be attached to graph state without the same structured design input."
            )
    return SupervisorValidationOutput(
        decision=output.decision,
        result=_graph_result(state, output.decision),
    )
