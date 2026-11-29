"""Common LangGraph ReAct runner used by tool-using specialist agents."""

from __future__ import annotations

import time
from typing import Any, Sequence

from langchain_core.callbacks import BaseCallbackHandler

from .logging import logger, publish_stream_event, request_log_id, summarize


class _LifecycleCallbacks(BaseCallbackHandler):
    """Log model and tool lifecycle metadata without recording message contents."""

    def __init__(self, agent_name: str) -> None:
        self.agent_name = agent_name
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
        started, recorded_kind, name = record if record else (None, kind, "unknown")
        elapsed = (time.perf_counter() - started) * 1000 if started is not None else -1.0
        logger.info(
            "event=%s.%s request=%s agent=%s run_id=%s elapsed_ms=%.1f %s",
            kind, status, request_log_id.get(), self.agent_name, key, elapsed, detail,
        )
        if recorded_kind in {"tool", "model"}:
            publish_stream_event({
                "kind": recorded_kind, "agent": self.agent_name,
                "name": name if recorded_kind == "tool" else "model",
                "status": status,
            })

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        name = ".".join(map(str, serialized.get("id", []))) or "chat_model"
        self._start("model", run_id, name)

    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        name = ".".join(map(str, serialized.get("id", []))) or "llm"
        self._start("model", run_id, name)

    def on_llm_end(self, response, *, run_id, **kwargs):
        usage = getattr(response, "llm_output", None) or {}
        token_usage = usage.get("token_usage") or usage.get("usage") or {}
        total_tokens = token_usage.get("total_tokens") if isinstance(token_usage, dict) else None
        detail = f"total_tokens={total_tokens}" if total_tokens is not None else ""
        self._finish("model", run_id, status="completed", detail=detail)

    def on_llm_error(self, error, *, run_id, **kwargs):
        self._finish("model", run_id, status="failed", detail=f"error_type={type(error).__name__}")

    def on_tool_start(self, serialized, input_str, *, run_id, inputs=None, **kwargs):
        name = serialized.get("name", "tool")
        fields = ",".join(sorted(map(str, inputs.keys()))) if isinstance(inputs, dict) else "unstructured"
        self._start("tool", run_id, name)
        logger.info(
            "event=tool.input request=%s agent=%s tool=%s run_id=%s input_fields=%s",
            request_log_id.get(), self.agent_name, name, run_id, fields,
        )

    def on_tool_end(self, output, *, run_id, **kwargs):
        self._finish("tool", run_id, status="completed", detail=f"result={summarize(output)}")

    def on_tool_error(self, error, *, run_id, **kwargs):
        self._finish("tool", run_id, status="failed", detail=f"error_type={type(error).__name__}")


def agent_callbacks(agent_name: str) -> list[BaseCallbackHandler]:
    """Create lifecycle callbacks for direct model/tool runnables outside the shared loop."""
    return [_LifecycleCallbacks(agent_name)]


def run_react_agent(
    *,
    model: Any,
    tools: Sequence[Any],
    system_prompt: str,
    user_message: Any | Sequence[Any],
    agent_name: str = "specialist",
    response_format: Any | None = None,
    max_iterations: int = 8,
) -> dict[str, Any]:
    """Run a specialist's ReAct loop and return its messages and optional schema output.

    Agent-specific prompts, tools, and Pydantic response schemas stay in each
    specialist's folder; only the shared loop setup lives here.
    """
    from langgraph.prebuilt import create_react_agent

    tool_list = list(tools)
    messages = list(user_message) if isinstance(user_message, (list, tuple)) else [user_message]
    # LangGraph counts both model and tool nodes toward recursion_limit.
    started = time.perf_counter()
    logger.info(
        "event=agent.started request=%s agent=%s model=%s tools=%s response_schema=%s max_iterations=%s",
        request_log_id.get(), agent_name, type(model).__name__,
        ",".join(getattr(tool, "name", type(tool).__name__) for tool in tool_list),
        getattr(response_format, "__name__", "none"), max_iterations,
    )
    try:
        agent = create_react_agent(
            model,
            tools=tool_list,
            prompt=system_prompt,
            response_format=response_format,
        )
        result = agent.invoke(
            {"messages": messages},
            config={
                "recursion_limit": max(10, max_iterations * 2 + 3),
                "callbacks": agent_callbacks(agent_name),
            },
        )
    except Exception as exc:
        logger.error(
            "event=agent.failed request=%s agent=%s elapsed_ms=%.1f error_type=%s",
            request_log_id.get(), agent_name, (time.perf_counter() - started) * 1000, type(exc).__name__,
        )
        raise
    logger.info(
        "event=agent.completed request=%s agent=%s elapsed_ms=%.1f messages=%s structured_output=%s",
        request_log_id.get(), agent_name, (time.perf_counter() - started) * 1000,
        len(result.get("messages", [])), response_format is not None,
    )
    return result

