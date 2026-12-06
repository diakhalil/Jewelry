"""Common LangGraph ReAct runner used by tool-using specialist agents."""

from __future__ import annotations

import time
import json
from typing import Any, Sequence

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import ValidationError

from .logging import (
    demo,
    demo_log_enabled,
    development_trace_enabled,
    preview,
    logger,
    print_development_trace,
    publish_stream_event,
    request_log_id,
    summarize,
)
from .provider import TRANSIENT_STATUSES, invoke_provider, provider_status, retry_pending


def tool_validation_feedback(error: ValidationError) -> str:
    """Return schema locations and error codes, without customer values."""
    issues = [
        {"field": ".".join(map(str, issue["loc"])), "error_type": issue["type"],
         "reason": issue["msg"][:180],
         **({"expected": issue["ctx"]["expected"]} if "expected" in issue.get("ctx", {}) else {})}
        for issue in error.errors(include_input=False, include_url=False)[:12]
    ]
    logger.warning("event=tool.schema_rejected issues=%s", json.dumps(issues))
    return "Correct these tool argument schema errors before resubmitting: " + json.dumps(issues)


class _LifecycleCallbacks(BaseCallbackHandler):
    """Log model and tool lifecycle metadata without recording message contents."""

    def __init__(self, agent_name: str, *, trace_messages: bool = False) -> None:
        self.agent_name = agent_name
        self.trace_messages = trace_messages
        self._started: dict[str, tuple[float, str, str]] = {}

    def _start(self, kind: str, run_id: Any, name: str) -> None:
        key = str(run_id)
        self._started[key] = (time.perf_counter(), kind, name)
        logger.info(
            "event=%s.started request=%s agent=%s name=%s run_id=%s",
            kind, request_log_id.get(), self.agent_name, name, key,
        )
        publish_stream_event({
            "kind": kind, "agent": self.agent_name,
            "name": name if kind == "tool" else "model", "status": "started",
        })

    def _finish(self, kind: str, run_id: Any, *, status: str, detail: str = "") -> None:
        key = str(run_id)
        record = self._started.pop(key, None)
        if record is None:
            return
        started, recorded_kind, name = record if record else (None, kind, "unknown")
        elapsed = (time.perf_counter() - started) * 1000 if started is not None else -1.0
        logger.info(
            "event=%s.%s request=%s agent=%s name=%s run_id=%s elapsed_ms=%.1f %s",
            kind, status, request_log_id.get(), self.agent_name, name, key, elapsed, detail,
        )
        if recorded_kind == "tool":
            demo("TOOL", "%s executed tool %s: %s (%.0f ms)", self.agent_name, name, status, elapsed)
        if recorded_kind in {"tool", "model"}:
            publish_stream_event({
                "kind": recorded_kind, "agent": self.agent_name,
                "name": name if recorded_kind == "tool" else "model",
                "status": status,
            })

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        if kwargs.get("metadata", {}).get("shecraft_agent", self.agent_name) != self.agent_name:
            return
        name = ".".join(map(str, serialized.get("id", []))) or "chat_model"
        self._start("model", run_id, name)
        if self.trace_messages and development_trace_enabled():
            batches = messages if messages and isinstance(messages[0], (list, tuple)) else [messages]
            for batch_index, batch in enumerate(batches):
                print_agent_message_trace(f"{self.agent_name}.model_input[{batch_index}]", batch)

    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        if kwargs.get("metadata", {}).get("shecraft_agent", self.agent_name) != self.agent_name:
            return
        name = ".".join(map(str, serialized.get("id", []))) or "llm"
        self._start("model", run_id, name)

    def on_llm_end(self, response, *, run_id, **kwargs):
        if str(run_id) in self._started:
            for batch in getattr(response, "generations", []) or []:
                for generation in batch:
                    if getattr(generation, "message", None) is not None:
                        demo_message(self.agent_name, generation.message)
        if self.trace_messages and development_trace_enabled():
            for batch_index, batch in enumerate(getattr(response, "generations", []) or []):
                for generation_index, generation in enumerate(batch):
                    message = getattr(generation, "message", None)
                    if message is not None:
                        print_agent_message_trace(
                            f"{self.agent_name}.model_output[{batch_index}:{generation_index}]",
                            [message],
                        )
        usage = getattr(response, "llm_output", None) or {}
        token_usage = usage.get("token_usage") or usage.get("usage") or {}
        total_tokens = token_usage.get("total_tokens") if isinstance(token_usage, dict) else None
        detail = f"total_tokens={total_tokens}" if total_tokens is not None else ""
        self._finish("model", run_id, status="completed", detail=detail)

    def on_llm_error(self, error, *, run_id, **kwargs):
        status = provider_status(error)
        retry = retry_pending() and status in TRANSIENT_STATUSES
        self._finish("model", run_id, status="skipped" if retry else "failed", detail=f"error_type={type(error).__name__} http_status={status} retry={retry}")

    def on_tool_start(self, serialized, input_str, *, run_id, inputs=None, **kwargs):
        if kwargs.get("metadata", {}).get("shecraft_agent", self.agent_name) != self.agent_name:
            return
        name = serialized.get("name", "tool")
        fields = ",".join(sorted(map(str, inputs.keys()))) if isinstance(inputs, dict) else "unstructured"
        self._start("tool", run_id, name)
        logger.info(
            "event=tool.input request=%s agent=%s tool=%s run_id=%s input_fields=%s",
            request_log_id.get(), self.agent_name, name, run_id, fields,
        )

    def on_tool_end(self, output, *, run_id, **kwargs):
        if str(run_id) in self._started and isinstance(output, ToolMessage):
            self._finish("tool", run_id, status="failed" if output.status == "error" else "completed",
                         detail=f"result={summarize(output)}")
            demo_message(self.agent_name, output)
            return
        if getattr(output, "status", None) == "error":
            self._finish("tool", run_id, status="failed", detail="error_type=ToolError")
            return
        self._finish("tool", run_id, status="completed", detail=f"result={summarize(output)}")

    def on_tool_error(self, error, *, run_id, **kwargs):
        self._finish("tool", run_id, status="failed", detail=f"error_type={type(error).__name__}")


def agent_callbacks(agent_name: str, *, trace_messages: bool = False) -> list[BaseCallbackHandler]:
    """Create lifecycle callbacks for direct model/tool runnables outside the shared loop."""
    return [_LifecycleCallbacks(agent_name, trace_messages=trace_messages)]


def demo_message(agent_name: str, message: Any) -> None:
    """One timeline line for a LangChain message: its type, tool calls or tool result."""
    if not demo_log_enabled():
        return
    if isinstance(message, AIMessage) and message.tool_calls:
        calls = ", ".join(f"{call.get('name')}({','.join(sorted(call.get('args', {})))})"
                          for call in message.tool_calls)
        demo("MESSAGE", "%s -> AIMessage with tool_calls: %s", agent_name, calls)
    elif isinstance(message, ToolMessage):
        demo("MESSAGE", "%s <- ToolMessage from %s [%s] %s", agent_name, message.name,
             message.status, preview(message.content, 70))
    elif isinstance(message, AIMessage):
        demo("MESSAGE", "%s -> AIMessage %s", agent_name, preview(message.content))
    else:
        demo("MESSAGE", "%s <- %s %s", agent_name, type(message).__name__,
             preview(getattr(message, "content", "")))


def demo_structured(agent_name: str, output: Any, via: str) -> None:
    """Show the validated Pydantic output: schema name and its key scalar fields."""
    if not demo_log_enabled() or output is None:
        return
    values = output.model_dump(mode="json") if hasattr(output, "model_dump") else dict(output)
    shown = {key: value for key, value in values.items()
             if isinstance(value, (str, int, float, bool)) and value not in ("", None)
             and key not in {"reply", "answer", "clarification"}}
    for key in ("reply", "answer", "clarification"):
        if values.get(key):
            shown[key] = preview(values[key], 60)
    demo("STRUCTURED", "%s -> %s via %s %s", agent_name, type(output).__name__, via,
         json.dumps(shown, ensure_ascii=False)[:300])


def print_agent_message_trace(agent_name: str, messages: Sequence[Any], *, system_prompt: str | None = None) -> None:
    """Print typed model messages and tool interactions for synthetic demos."""
    transcript: list[dict[str, Any]] = []
    if system_prompt is not None:
        transcript.append({"type": "SystemMessage", "content": system_prompt})
    for message in messages:
        entry: dict[str, Any] = {
            "type": type(message).__name__,
            "content": getattr(message, "content", ""),
        }
        if isinstance(message, AIMessage):
            entry["tool_calls"] = [
                {
                    "name": call.get("name"),
                    "id": call.get("id"),
                    "arguments": call.get("args", {}),
                }
                for call in (getattr(message, "tool_calls", None) or [])
            ]
        if isinstance(message, ToolMessage):
            entry.update({
                "tool_name": message.name,
                "tool_call_id": message.tool_call_id,
                "status": message.status,
            })
        transcript.append(entry)
    print_development_trace(f"langchain_messages agent={agent_name}", transcript)


def run_react_agent(
    *,
    model: Any,
    tools: Sequence[Any],
    system_prompt: str,
    user_message: Any | Sequence[Any],
    agent_name: str = "specialist",
    response_format: Any | None = None,
    max_iterations: int = 8,
    max_concurrency: int | None = None,
) -> dict[str, Any]:
    """Run a specialist's ReAct loop and return its messages and optional schema output.

    Agent-specific prompts, tools, and Pydantic response schemas stay in each
    specialist's folder; only the shared loop setup lives here.
    """
    from langgraph.prebuilt import create_react_agent

    tool_list = [tool.model_copy(update={"handle_validation_error": tool_validation_feedback}) if isinstance(tool, BaseTool) else tool for tool in tools]
    if response_format is not None:
        def submit_final_response(**values):
            return response_format.model_validate(values).model_dump()

        tool_list.append(StructuredTool.from_function(
            func=submit_final_response, name="submit_final_response",
            description="Submit the final validated result. Customer-supplied preferences require no lookup: submit them directly. External factual claims require observed tool evidence. Use clarification or missing-information fields when a valid configuration cannot be produced.",
            args_schema=response_format, return_direct=True, handle_validation_error=tool_validation_feedback,
        ))
        system_prompt += "\nFinish by calling submit_final_response with your complete validated output. Observe required tool evidence before submitting. Submit missing information or clarification immediately when necessary. Do not repeat completed checks."
    messages = list(user_message) if isinstance(user_message, (list, tuple)) else [user_message]
    # LangGraph counts both model and tool nodes toward recursion_limit.
    started = time.perf_counter()
    logger.info(
        "event=agent.started request=%s agent=%s model=%s tools=%s response_schema=%s max_iterations=%s",
        request_log_id.get(), agent_name, type(model).__name__,
        ",".join(getattr(tool, "name", type(tool).__name__) for tool in tool_list),
        getattr(response_format, "__name__", "none"), max_iterations,
    )
    if demo_log_enabled():
        demo("MESSAGE", "%s <- SystemMessage (%s chars of agent instructions)", agent_name, len(system_prompt))
        for message in messages:
            demo_message(agent_name, message)
    try:
        bound_model = model.bind_tools(tool_list) if tool_list else model

        def select_model(state, runtime):
            return RunnableLambda(lambda messages, config: invoke_provider(bound_model, messages, config=config))

        agent = create_react_agent(
            select_model,
            tools=tool_list,
            prompt=system_prompt,
        )
        result = agent.invoke(
            {"messages": messages},
            config={
                "recursion_limit": max(10, max_iterations * 2 + 3),
                **({"max_concurrency": max_concurrency} if max_concurrency is not None else {}),
                "callbacks": agent_callbacks(agent_name),
                "metadata": {"shecraft_agent": agent_name},
            },
        )
        print_agent_message_trace(
            agent_name,
            result.get("messages", []),
            system_prompt=system_prompt,
        )
        final_message = next((message for message in reversed(result.get("messages", []))
                              if isinstance(message, ToolMessage) and message.name == "submit_final_response" and message.status != "error"), None)
        if response_format is not None and final_message is not None:
            payload = json.loads(final_message.content) if isinstance(final_message.content, str) else final_message.content
            result["structured_response"] = response_format.model_validate(payload)
        elif response_format is not None:
            # Gemini requires a user or tool turn at the end of every request.
            # Keep the ReAct transcript intact and request its validated output.
            structured_messages = [
                SystemMessage(content=system_prompt),
                *result.get("messages", []),
                HumanMessage(content="Return the final structured result for the customer request above, using the observed tool evidence and preserving missing information."),
            ]
            result["structured_response"] = invoke_provider(model.with_structured_output(response_format),
                structured_messages, config={"callbacks": agent_callbacks(agent_name), "metadata": {"shecraft_agent": agent_name}},
            )
        if response_format is not None:
            demo_structured(agent_name, result.get("structured_response"),
                            "submit_final_response" if final_message is not None else "with_structured_output")
    except Exception as exc:
        logger.error(
            "event=agent.failed request=%s agent=%s elapsed_ms=%.1f error_type=%s error=%r",
            request_log_id.get(), agent_name, (time.perf_counter() - started) * 1000,
            type(exc).__name__, exc,
        )
        raise
    logger.info(
        "event=agent.completed request=%s agent=%s elapsed_ms=%.1f messages=%s structured_output=%s",
        request_log_id.get(), agent_name, (time.perf_counter() - started) * 1000,
        len(result.get("messages", [])), response_format is not None,
    )
    return result

