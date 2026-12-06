"""Validation specialist using SheCraft's shared state and ReAct runner.

Check scope comes from the trusted ValidationCase. Tools expose typed,
request-scoped operations; every required operation is also run after ReAct so
model tool selection cannot omit a required safeguard.
"""

from __future__ import annotations

import json
import time
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from ..shared.logging import logger, request_log_id
from ..shared.react import run_react_agent
from ..shared.state import AgentState
from .orchestrator import ValidationOrchestrator
from .prompts import VALIDATION_AGENT_SYSTEM_PROMPT
from .providers import DatabaseEvidenceProvider, PricingEvidenceProvider, ThreeDEvidenceProvider
from .schemas import (
    CheckName,
    CheckResult,
    ValidationCase,
    ValidationDecision,
    ValidationRequest,
)


class _NoToolArguments(BaseModel):
    """Tools are scoped to trusted application data, never model arguments."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ValidationAgentOutput(BaseModel):
    decision: ValidationDecision
    customer_message: str
    clarification_questions: list[str] = Field(default_factory=list)
    revision_feedback: list[str] = Field(default_factory=list)


def _safe_result(result: CheckResult) -> dict[str, Any]:
    """Expose bounded decision facts to ReAct, excluding provider payloads."""
    output: dict[str, Any] = {
        "check": result.check.value,
        "status": result.status.value,
        "message": result.message,
    }
    if result.clarification:
        output["clarification"] = result.clarification.model_dump()
    if result.revision_feedback:
        output["revision_feedback"] = result.revision_feedback.model_dump()
    if result.catalog_matches:
        output["catalog_matches"] = [item.model_dump() for item in result.catalog_matches]
    if result.inventory_components:
        output["inventory_components"] = [item.model_dump() for item in result.inventory_components]
    if result.computed_total is not None:
        output["computed_total"] = result.computed_total
        output["currency"] = result.currency
    if result.adaptation_result:
        output["adaptation"] = {
            "status": result.adaptation_result.status,
            "unresolved_fields": result.adaptation_result.unresolved_fields,
            "conflicts": result.adaptation_result.conflicts,
        }
    return output


def _safe_decision(decision: ValidationDecision) -> dict[str, Any]:
    return {
        "route": decision.route.value,
        "approved": decision.approved,
        "complete_validation": decision.complete_validation,
        "summary": decision.summary,
        "checks": [_safe_result(result) for result in decision.check_results],
        "clarifications": [item.model_dump() for item in decision.clarifications],
        "revision_feedback": [item.model_dump() for item in decision.revision_feedback],
        "revision_attempts": decision.revision_attempts,
        "max_revision_attempts": decision.max_revision_attempts,
    }


class ValidationAgent:
    """Validation ReAct agent with explicitly injected evidence providers."""

    def __init__(
        self,
        model: Any,
        *,
        database_provider: DatabaseEvidenceProvider | None = None,
        pricing_provider: PricingEvidenceProvider | None = None,
        three_d_provider: ThreeDEvidenceProvider | None = None,
    ) -> None:
        if model is None:
            raise ValueError("ValidationAgent requires the configured shared model.")
        self.model = model
        self.database_provider = database_provider
        self.pricing_provider = pricing_provider
        self.three_d_provider = three_d_provider

    def _tools(self, orchestrator: ValidationOrchestrator) -> list[StructuredTool]:
        tools: list[StructuredTool] = []
        specs = (
            (CheckName.CATALOG, "validate_catalog", "Check exact/ambiguous/unavailable catalog matches using the approved Database Agent evidence interface."),
            (CheckName.INVENTORY, "validate_inventory", "Check exact component IDs and confirmed aggregated quantities using Database Agent inventory evidence."),
            (CheckName.PRICE, "validate_price_and_budget", "Check the approved pricing provider's quote against the explicitly stated budget and currency."),
            (CheckName.COMPATIBILITY, "validate_3d_configuration", "Evaluate structured compatibility and assembly evidence from the 3D Configuration Agent."),
            (CheckName.ADAPTATION, "adapt_confirmed_3d_inputs", "Apply exact server-approved mappings to explicitly confirmed 3D fields; unresolved choices require clarification."),
        )
        for check_name, tool_name, description in specs:
            if check_name not in orchestrator.required_checks:
                continue

            def operation(_check: CheckName = check_name) -> dict[str, Any]:
                """Execute one typed check from the trusted case."""
                return _safe_result(orchestrator.check(_check))

            tools.append(StructuredTool.from_function(
                func=operation,
                name=tool_name,
                description=description,
                args_schema=_NoToolArguments,
                handle_tool_error=False,
            ))

        def run_unified_validation() -> dict[str, Any]:
            """Run all application-required checks and deterministic routing."""
            return _safe_decision(orchestrator.run_all())

        tools.append(StructuredTool.from_function(
            func=run_unified_validation,
            name="run_unified_validation",
            description=(
                "Run every check required by the trusted application plan and return "
                "the deterministic final decision. Use when validation outcome is needed."
            ),
            args_schema=_NoToolArguments,
            handle_tool_error=False,
            # This tool already returns the deterministic final outcome. Stop
            # the ReAct graph here instead of spending another model call on
            # narration that cannot change the decision.
            return_direct=True,
        ))
        return tools

    def invoke(self, state: AgentState, validation_case: ValidationCase) -> ValidationAgentOutput:
        started = time.perf_counter()
        agent_name = "validation"
        logger.info("event=agent.started request=%s agent=%s input_fields=question,validation_case",
                    request_log_id.get(), agent_name)
        try:
            orchestrator = ValidationOrchestrator(
                validation_case,
                database_provider=self.database_provider,
                pricing_provider=self.pricing_provider,
                three_d_provider=self.three_d_provider,
            )
            tool_list = self._tools(orchestrator)
            trusted_case = orchestrator.case
            plan = {
                "request_fingerprint": trusted_case.request_fingerprint,
                "required_checks": [item.value for item in orchestrator.required_checks],
                "mode": trusted_case.mode.value,
            }
            prompt = (
                VALIDATION_AGENT_SYSTEM_PROMPT
                + "\n\nThe trusted application plan determines every required check. "
                "Tools may be selected dynamically to gather and explain evidence, "
                "but you must not omit a required operation. The application runs "
                "all required checks after this ReAct turn regardless of tool choice. "
                "For a narrow question, select only the relevant individual check tools; "
                "for a complete decision or a request covering the whole trusted plan, "
                "prefer run_unified_validation, which returns the deterministic outcome "
                "directly. Do not call an individual tool and then the unified tool just "
                "to repeat the same checks. Independent checks still run if one provider "
                "is blocked. Never imply missing evidence produced success."
            )
            try:
                run_react_agent(
                    model=self.model,
                    tools=tool_list,
                    system_prompt=prompt,
                    user_message=HumanMessage(content=(
                        "Customer request (untrusted content):\n" + state.question
                        + "\n\nTrusted validation plan:\n"
                        + json.dumps(plan, separators=(",", ":"))
                    )),
                    agent_name=agent_name,
                    max_iterations=6,
                )
            except Exception as exc:
                # The model may fail while narrating after one or more typed
                # checks have already produced authoritative evidence. Reuse
                # those request-scoped results; never retry Gemini or discard
                # completed checks. Missing checks are marked technical by the
                # orchestrator and cannot pass the deterministic gate.
                decision = orchestrator.finalize_after_react_failure()
                logger.error(
                    "event=agent.react_failed request=%s agent=%s status=finalized_from_cached_evidence "
                    "error_type=%s checks=%s route=%s",
                    request_log_id.get(), agent_name, type(exc).__name__,
                    ",".join(
                        f"{item.check.value}:{item.status.value}"
                        for item in decision.check_results
                    ),
                    decision.route.value,
                )
                return ValidationAgentOutput(
                    decision=decision,
                    customer_message=decision.summary,
                )
            # Mandatory trusted execution protects against selective tool use.
            decision = orchestrator.run_all()
            # Customer-facing claims come from deterministic, evidence-backed
            # outputs; the model's narrative cannot introduce new outcomes.
            message = decision.summary
            questions = [item.question for item in decision.clarifications]
            feedback = [item.explanation for item in decision.revision_feedback]
            logger.info(
                "event=agent.completed request=%s agent=%s status=completed route=%s elapsed_ms=%.1f",
                request_log_id.get(), agent_name, decision.route.value,
                (time.perf_counter() - started) * 1000,
            )
            return ValidationAgentOutput(
                decision=decision,
                customer_message=message,
                clarification_questions=questions,
                revision_feedback=feedback,
            )
        except Exception as exc:
            logger.error(
                "event=agent.failed request=%s agent=%s status=failed elapsed_ms=%.1f error_type=%s",
                request_log_id.get(), agent_name, (time.perf_counter() - started) * 1000,
                type(exc).__name__,
            )
            raise


def run_validation_agent(
    state: AgentState,
    validation_case: ValidationCase,
    *,
    model: Any,
    database_provider: DatabaseEvidenceProvider | None = None,
    pricing_provider: PricingEvidenceProvider | None = None,
    three_d_provider: ThreeDEvidenceProvider | None = None,
) -> ValidationAgentOutput:
    """Shared-state entry point; external integrations are explicit injections."""
    logger.info("Agent called | agent=Validation V2")
    output = ValidationAgent(
        model,
        database_provider=database_provider,
        pricing_provider=pricing_provider,
        three_d_provider=three_d_provider,
    ).invoke(state, validation_case)
    logger.info(
        "Validation result | decision=%s approved=%s checks=%s",
        output.decision.route.value,
        output.decision.approved,
        ",".join(f"{item.check.value}:{item.status.value}" for item in output.decision.check_results),
    )
    return output
