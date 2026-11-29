"""The shared supervisor graph. Only model-issued tool calls dispatch specialists or checks."""

import logging
import json
import os
import re
from collections.abc import Callable, Mapping
from typing import Any, Literal

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_core.runnables import RunnableConfig
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field, ValidationError

from .brief import Brief, RequirementsUpdate, apply_update, menu_update
from .prompts import REQUIREMENTS, STRUCTURE, SUPERVISOR
from .tools import REQUIREMENTS_TOOLS
from src.validation.agent import (
    ValidationAgentRequest,
    ValidationAgentState,
    run_focused_catalog_validation_agent,
    run_validation_agent,
)
from src.validation.brief_adapter import adapt_brief_to_validation_request

logger = logging.getLogger("uvicorn.error.shecraft.agents")


class DelegateRequirements(BaseModel):
    """Delegate a customer design request, preference revision or storefront options question."""
    request: str


class ConsultGuides(BaseModel):
    """Consult the jewelry knowledge specialist for a standalone factual question and cited sources."""
    question: str


class DelegateValidation(BaseModel):
    """Delegate a requested catalog, inventory, pricing, or compatibility check."""
    request: str = Field(min_length=1)
    scope: Literal["focused_catalog"] | None = None


class _InvalidValidationDelegation(ValueError):
    """The supervisor emitted an incomplete validation tool request."""


class Conversation(BaseModel):
    message: str
    conversation_id: str = ""
    history: list[AnyMessage] = Field(default_factory=list)
    brief: Brief = Field(default_factory=Brief)
    # The working state is cleared at the start of each turn. Commit the draft only on success.
    draft: Brief = Field(default_factory=Brief)
    supervisor_work: list[AnyMessage] = Field(default_factory=list)
    requirements_work: list[AnyMessage] = Field(default_factory=list)
    pending: list[dict] = Field(default_factory=list)
    sources: list[dict] = Field(default_factory=list)
    validation_results: list[dict] = Field(default_factory=list)
    validation_delegations: int = 0
    answer: str = ""


def activity(message: str):
    get_stream_writer()({"type": "progress", "message": message})


def trace(message):
    if os.getenv("SHECRAFT_AGENT_TRACE", "").lower() in {"1", "true"}:
        # Log public text/tool messages, excluding model thought blocks and opaque signatures.
        content = message.text
        logger.info("%s %s %s", type(message).__name__, content,
                    getattr(message, "tool_calls", "") or getattr(message, "tool_call_id", ""))


def text_message(content):
    message = SystemMessage(content=content)
    trace(message)
    return message


def _catalog_result_summary(validation_results: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Extract only returned catalog status, IDs, and resolved values for chat rendering."""
    checks = validation_results.get("checks", {}) if isinstance(validation_results, Mapping) else {}
    check = checks.get("catalog", {}) if isinstance(checks, Mapping) else {}
    result = check.get("result", {}) if isinstance(check, Mapping) else {}
    if not isinstance(result, Mapping):
        return None

    candidates: list[dict[str, Any]] = []
    alternatives: list[dict[str, Any]] = []
    matches = result.get("matches", {})
    if isinstance(matches, Mapping):
        for group in matches.values():
            entries = group if isinstance(group, list) else [group]
            for entry in entries:
                if not isinstance(entry, Mapping):
                    continue
                for key, target in (("candidates", candidates), ("alternatives", alternatives)):
                    values = entry.get(key, [])
                    if isinstance(values, list):
                        target.extend(dict(value) for value in values if isinstance(value, Mapping))
    return {
        "status": result.get("status", check.get("status") if isinstance(check, Mapping) else None),
        "resolved": result.get("resolved"),
        "candidates": candidates,
        "alternatives": alternatives,
    }


def _focused_catalog_observations(agent_state: ValidationAgentState) -> list[dict[str, Any]]:
    """Return actual catalog tool outputs, preserving candidates and alternatives verbatim."""
    observations = getattr(agent_state, "tool_observations", None) or []
    return [
        dict(item["result"])
        for item in observations
        if isinstance(item, Mapping)
        and item.get("tool") == "resolve_catalog"
        and isinstance(item.get("result"), Mapping)
    ]


def _direct_catalog_request(
    conversation_id: str,
    customer_message: str,
    delegation_request: str,
) -> ValidationAgentRequest:
    """Build a current-turn-only catalog request without synthesizing component data."""
    return ValidationAgentRequest(
        session_id=conversation_id,
        customer_preferences={
            "conversation_id": conversation_id,
            "validation_scope": "focused_catalog_only",
            "source": "current_turn",
        },
        proposed_design=None,
        budget=None,
        inventory_request={},
        price_request=None,
        catalog_preferences=None,
        three_d_configuration=None,
        three_d_field_provenance=None,
        three_d_confirmed_components=None,
        three_d_approved_mappings=None,
        revision_state=None,
        message=(
            "Current customer message (source of requested catalog attributes):\n"
            f"{customer_message}\n\n"
            "Supervisor validation request (current turn):\n"
            f"{delegation_request}\n\n"
            "Scope: focused catalog lookup only. Use only explicit customer attributes and the current "
            "catalog tool contract. Do not infer IDs, quantities, stock, price, compatibility, or approval."
        ),
    )


def _requests_complete_validation(customer_message: str, delegation_request: str) -> bool:
    text = f"{customer_message}\n{delegation_request}".casefold()
    return bool(re.search(
        r"\b(?:complete validation|fully validate|full design validation|final approval|"
        r"approve (?:this|the) design|approval (?:for|of) (?:this|the) design|"
        r"all (?:validation )?checks|ready for production)\b",
        text,
    ))


def build_graph(
    knowledge: Callable[[str], dict],
    model=None,
    validation_agent_runner=None,
    focused_catalog_validation_runner=None,
):
    if model is None:
        model = ChatGoogleGenerativeAI(
            model=os.getenv("REQUIREMENTS_MODEL", "gemini-3.5-flash-lite"),
            api_key=os.environ["GEMINI_API_KEY"], vertexai=False,
            timeout=45, max_retries=2,
            rate_limiter=InMemoryRateLimiter(requests_per_second=0.2, max_bucket_size=1),
        )
    supervisor = model.bind_tools([DelegateRequirements, ConsultGuides, DelegateValidation])
    specialist = model.bind_tools(REQUIREMENTS_TOOLS)
    structure = model.with_structured_output(RequirementsUpdate, method="json_schema")
    tools = {tool.name: tool for tool in REQUIREMENTS_TOOLS}
    progress = {
        "check_required_fields": "Checking which design details are still needed…",
        "check_preference_consistency": "Checking your preferences for conflicts…",
        "lookup_supported_options": "Looking up supported jewelry options…",
    }

    def begin(state: Conversation, config: RunnableConfig):
        user = HumanMessage(content=state.message)
        trace(user)
        conversation_id = state.conversation_id or str(
            config.get("configurable", {}).get("thread_id", "")
        )
        draft, answer = state.brief, ""
        selected = menu_update(draft, state.message)
        if selected:
            activity("Saving your selection…")
            draft, answer = apply_update(draft, selected, state.message)
        return {"conversation_id": conversation_id, "supervisor_work": [user],
                "requirements_work": [], "pending": [], "draft": draft.model_dump(),
                "answer": answer, "sources": [], "validation_results": [],
                "validation_delegations": 0}

    def coordinate(state: Conversation):
        activity("Finding the right specialist…")
        system = text_message(SUPERVISOR + "\nCurrent design brief: " + state.draft.model_dump_json())
        result = supervisor.invoke([system, *state.history[-12:], *state.supervisor_work])
        trace(result)
        pending = list(result.tool_calls)
        # Requirements may revise the persisted Brief this turn. Schedule that
        # already-selected tool before validation, irrespective of model call
        # ordering, so validation sees the updated draft rather than stale data.
        if any(call.get("name") == "DelegateValidation" for call in pending):
            pending = [call for call in pending if call.get("name") == "DelegateRequirements"] + [
                call for call in pending if call.get("name") != "DelegateRequirements"
            ]
        return {"supervisor_work": [*state.supervisor_work, result], "pending": pending}

    def route(state: Conversation) -> Literal["customer_requirements", "gemstone_knowledge", "validation", "finish"]:
        if not state.pending:
            return "finish"
        name = state.pending[0]["name"]
        if name == "DelegateRequirements":
            return "customer_requirements"
        if name == "ConsultGuides":
            return "gemstone_knowledge"
        if name == "DelegateValidation":
            return "validation"
        raise ValueError("Unknown supervisor delegation")

    def observation(state, content, **updates):
        call = state.pending[0]
        msg = ToolMessage(content=content, name=call["name"], tool_call_id=call["id"])
        trace(msg)
        return {"supervisor_work": [*state.supervisor_work, msg], "pending": state.pending[1:],
                "requirements_work": [], **updates}

    def requirements(state: Conversation):
        if not state.requirements_work:
            activity("Reading your design preferences…")
            request = DelegateRequirements.model_validate(state.pending[0]["args"]).request
            work = [HumanMessage(content=f"Customer message: {state.message}\nSupervisor handoff: {request}")]
        else:
            work = state.requirements_work
        system = text_message(REQUIREMENTS + "\nSaved brief: " + state.draft.model_dump_json())
        result = specialist.invoke([system, *state.history[-12:], *work])
        trace(result)
        return {"requirements_work": [*work, result]}

    def run_tools(state: Conversation):
        work = list(state.requirements_work)
        for call in state.requirements_work[-1].tool_calls:
            tool = tools.get(call["name"])
            if tool is None:
                msg = ToolMessage(content="Unknown requirements tool.", tool_call_id=call["id"])
            else:
                activity(progress[tool.name])
                try:
                    msg = tool.invoke(call)
                except ValidationError:
                    msg = ToolMessage(content="Invalid tool arguments. Check the tool schema and correct the input.",
                                      name=tool.name, tool_call_id=call["id"], status="error")
            trace(msg)
            work.append(msg)
        return {"requirements_work": work}

    def save_requirements(state: Conversation):
        activity("Preparing your design brief…")
        system = text_message(STRUCTURE + "\nSaved brief: " + state.draft.model_dump_json())
        update = structure.invoke([system, *state.history[-12:], *state.requirements_work,
                                   HumanMessage(content="Extract the update from the customer's exact message:\n" + state.message)])
        brief, reply = apply_update(state.draft, update, state.message)
        if os.getenv("SHECRAFT_AGENT_TRACE", "").lower() in {"1", "true"}:
            logger.info("RequirementsUpdate %s", update.model_dump_json())
            logger.info("Brief %s", brief.model_dump_json())
        return observation(state, reply, draft=brief.model_dump(), answer=reply)

    def consult(state: Conversation):
        activity("Searching the jewelry guides…")
        question = ConsultGuides.model_validate(state.pending[0]["args"]).question
        result = knowledge(question)
        # Each RAG call numbers its citations from 1. Keep labels unique if the
        # supervisor asks more than one guide question during the same turn.
        counts = {prefix: sum(s["label"].startswith(prefix) for s in state.sources) for prefix in ("T", "I")}
        labels = {}
        sources = list(state.sources)
        for source in result["sources"]:
            old = source["label"]
            prefix = old[0]
            counts[prefix] += 1
            labels[old] = f"{prefix}{counts[prefix]}"
            sources.append({**source, "label": labels[old]})
        answer = re.sub(r"\b[TI]\d+\b", lambda m: labels.get(m[0], m[0]), result["answer"])
        return observation(state, answer, sources=sources)

    def validate(state: Conversation):
        call = state.pending[0]
        validation_result: dict[str, Any]
        try:
            try:
                handoff = DelegateValidation.model_validate(call.get("args", {}))
                if not handoff.request.strip():
                    raise _InvalidValidationDelegation
            except ValidationError as exc:
                raise _InvalidValidationDelegation from exc
            if state.validation_delegations >= 1:
                validation_result = {
                    "status": "clarification_required",
                    "scope": "not_run",
                    "response": "Only one Validation Agent delegation can run per supervisor turn. Combine the requested checks or ask again.",
                    "clarifications": [{
                        "code": "multiple_validation_delegations",
                        "message": "The supervisor selected multiple validation calls in one turn; no additional call was run.",
                        "fields": ["DelegateValidation"],
                    }],
                    "revision_feedback": [],
                    "approval_claim_allowed": False,
                    "agent_state": None,
                }
            else:
                if not state.conversation_id:
                    raise ValueError("Supervisor conversation ID is required for validation session isolation.")
                direct_catalog = (
                    handoff.scope == "focused_catalog"
                    and not _requests_complete_validation(state.message, handoff.request)
                )
                if direct_catalog:
                    request = _direct_catalog_request(
                        state.conversation_id, state.message, handoff.request
                    )
                    adapter_payload = {
                        "status": "focused_catalog_only",
                        "request": request.model_dump(mode="json"),
                        "catalog_preferences": None,
                        "preference_provenance": [],
                        "clarifications": [],
                        "ready_for_focused_catalog_check": True,
                        "ready_for_complete_validation": False,
                        "direct_current_turn": True,
                    }
                    ready_for_catalog = True
                    ready_for_complete = False
                    status = "focused_catalog_only"
                else:
                    adapter = adapt_brief_to_validation_request(
                        state.draft,
                        state.conversation_id,
                        message=(
                            f"Customer message: {state.message}\n"
                            f"Supervisor validation request: {handoff.request}\n"
                            "Adapter scope: focused catalog lookup only. The Requirements Brief is not a canonical design and cannot establish complete validation or approval."
                        ),
                    )
                    request = adapter.request
                    adapter_payload = adapter.model_dump(mode="json")
                    ready_for_catalog = adapter.ready_for_focused_catalog_check
                    ready_for_complete = adapter.ready_for_complete_validation
                    status = adapter.status
                agent_state_payload = None
                agent_response = ""
                agent_clarifications: list[dict[str, Any]] = []
                revision_feedback: list[dict[str, Any]] = []

                if ready_for_catalog:
                    if direct_catalog:
                        runner = focused_catalog_validation_runner or run_focused_catalog_validation_agent
                    else:
                        runner = validation_agent_runner or run_validation_agent
                    raw_result = runner(request)
                    agent_state = (
                        raw_result if isinstance(raw_result, ValidationAgentState)
                        else ValidationAgentState.model_validate(raw_result)
                    )
                    agent_state_payload = agent_state.model_dump(mode="json")
                    catalog_summary = _catalog_result_summary(agent_state.validation_results)
                    direct_catalog_results = _focused_catalog_observations(agent_state)
                    if direct_catalog_results:
                        catalog_summary = (
                            direct_catalog_results[0]
                            if len(direct_catalog_results) == 1
                            else {"results": direct_catalog_results}
                        )
                    decision = agent_state.routing_decision or {}
                    route_name = decision.get("route") if isinstance(decision, dict) else None
                    evidence = agent_state.validation_evidence or {}
                    approval_allowed = bool(
                        ready_for_complete
                        and evidence.get("complete_validation") is True
                        and evidence.get("valid") is True
                        and decision.get("approved") is True
                    )
                    candidate_response = (
                        agent_state.deterministic_response
                        or agent_state.final_response
                        or agent_state.agent_response
                    )
                    response_claims_approval = bool(re.search(
                        r"\b(?:the design (?:is|has been) approved|approval granted|"
                        r"complete validation passed|ready for production)\b",
                        candidate_response,
                        flags=re.IGNORECASE,
                    ))
                    # This supervisor delegation never establishes complete
                    # validation. Suppress malformed/stale approval claims.
                    if not approval_allowed and (route_name == "approved" or decision.get("approved") is True or response_claims_approval):
                        agent_response = (
                            "The focused check does not establish complete design validation or approval."
                        )
                    else:
                        agent_response = candidate_response
                    agent_clarifications = [dict(item) for item in agent_state.clarification_requests]
                    handoff_data = agent_state.handoff or {}
                    feedback = handoff_data.get("feedback", []) if isinstance(handoff_data, dict) else []
                    revision_feedback = [dict(item) for item in feedback if isinstance(item, dict)]
                    if route_name == "technical_error":
                        status = "technical_error"
                    elif route_name in {"clarification_required", "revision_required", "retry_limit_reached"}:
                        status = route_name
                    elif route_name == "approved":
                        status = "incomplete"
                    else:
                        status = "focused_catalog_only"
                else:
                    catalog_summary = None
                    agent_response = "The current request does not provide enough supported data to run a catalog check."

                adapter_clarifications = [] if direct_catalog else adapter.clarifications
                combined_clarifications = [*adapter_clarifications, *agent_clarifications]
                validation_result = {
                    "status": status,
                    "scope": "focused_catalog_only" if ready_for_catalog else "not_run",
                    "request_summary": handoff.request,
                    "session_id": request.session_id,
                    "direct_current_turn": direct_catalog,
                    "adapter": adapter_payload,
                    "agent_state": agent_state_payload,
                    "catalog_result": catalog_summary,
                    "agent_route": route_name if ready_for_catalog else None,
                    "response": agent_response,
                    "clarifications": combined_clarifications,
                    "revision_feedback": revision_feedback,
                    "approval_claim_allowed": False,
                }
        except _InvalidValidationDelegation:
            validation_result = {
                "status": "clarification_required",
                "scope": "not_run",
                "response": "Please specify what you want the Validation Agent to check.",
                "clarifications": [{
                    "code": "validation_request_missing",
                    "message": "The supervisor's validation handoff did not include a usable request.",
                    "fields": ["DelegateValidation.request"],
                }],
                "revision_feedback": [],
                "approval_claim_allowed": False,
                "agent_state": None,
            }
        except Exception as exc:
            logger.warning("Supervisor validation delegation failed (%s)", type(exc).__name__)
            validation_result = {
                "status": "technical_error",
                "scope": "not_run",
                "response": "Validation could not be completed because of a technical error. No design conclusion or approval was produced.",
                "clarifications": [],
                "revision_feedback": [],
                "approval_claim_allowed": False,
                "error_type": type(exc).__name__,
            }

        prior = list(state.validation_results)
        prior.append(validation_result)
        return observation(
            state,
            json.dumps(validation_result, ensure_ascii=False, default=str),
            validation_results=prior,
            validation_delegations=state.validation_delegations + 1,
        )

    def finish(state: Conversation):
        # A supervisor paraphrase can invent readiness, delegation or a second question.
        # Preserve cited guide answers and render the final validated brief response last.
        observations = [m for m in state.supervisor_work if isinstance(m, ToolMessage)]
        parts = [m.text for m in observations if m.name == "ConsultGuides"]
        if state.answer:
            parts.append(state.answer)
        for result in state.validation_results:
            response = str(result.get("response") or "Validation result is available in the structured result.")
            parts.append("Validation Agent: " + response)
            catalog_result = result.get("catalog_result")
            if isinstance(catalog_result, dict):
                parts.append("Catalog result: " + json.dumps(catalog_result, ensure_ascii=False, default=str))
            if result.get("status") != "technical_error":
                parts.append("This focused check does not establish complete design validation or approval.")
            for clarification in result.get("clarifications", []):
                if isinstance(clarification, dict) and clarification.get("message"):
                    parts.append("Clarification: " + str(clarification["message"]))
        answer = "\n\n".join(parts) if parts else state.supervisor_work[-1].text
        if not answer.strip():
            raise ValueError("The supervisor returned an empty response")
        history = [*state.history[-10:], HumanMessage(content=state.message), AIMessage(content=answer)]
        return {"brief": state.draft.model_dump(), "history": history, "answer": answer,
                "sources": state.sources, "validation_results": state.validation_results}

    graph = StateGraph(Conversation)
    for name, node in (("begin", begin), ("supervisor", coordinate),
                       ("customer_requirements", requirements), ("requirements_tools", run_tools),
                       ("requirements_output", save_requirements), ("gemstone_knowledge", consult),
                       ("validation", validate), ("finish", finish)):
        graph.add_node(name, node)
    graph.add_edge(START, "begin")
    graph.add_conditional_edges("begin", lambda state: "finish" if state.answer else "supervisor", ["finish", "supervisor"])
    graph.add_conditional_edges("supervisor", route)
    graph.add_conditional_edges("customer_requirements",
        lambda state: "requirements_tools" if state.requirements_work[-1].tool_calls else "requirements_output",
        ["requirements_tools", "requirements_output"])
    graph.add_edge("requirements_tools", "customer_requirements")
    for node in ("requirements_output", "gemstone_knowledge", "validation"):
        graph.add_conditional_edges(node, route)
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=InMemorySaver())
