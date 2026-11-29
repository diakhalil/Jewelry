"""Shared request-aware logging for the SheCraft agent graph."""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any


logger = logging.getLogger("shecraft.agent")
logger.propagate = False
request_log_id: ContextVar[str] = ContextVar("request_log_id", default="-")
_stream_event_sink: ContextVar[Any | None] = ContextVar("agent_stream_event_sink", default=None)


def publish_stream_event(event: dict[str, Any]) -> None:
    """Forward a safe lifecycle event to an active UI stream, if one is attached."""
    sink = _stream_event_sink.get()
    if sink is None:
        return
    safe_event = {
        key: value for key, value in event.items()
        if key in {"kind", "agent", "name", "status", "route"}
        and isinstance(value, (str, int, float, bool, type(None)))
    }
    try:
        sink(safe_event)
    except Exception as exc:
        logger.warning("event=stream.publish_failed request=%s error_type=%s", request_log_id.get(), type(exc).__name__)


@contextmanager
def stream_event_context(sink):
    """Attach an event sink to the current request without changing normal calls."""
    token = _stream_event_sink.set(sink)
    try:
        yield
    finally:
        _stream_event_sink.reset(token)


@contextmanager
def agent_logging(*, env_name: str = "AGENT_LOG_PATH", default_filename: str = "shecraft-agents.log"):
    """Configure console and rotating file logs for all agent modules."""
    root = Path(__file__).resolve().parents[3]
    configured_path = os.getenv(env_name)
    if env_name == "AGENT_LOG_PATH":
        configured_path = configured_path or os.getenv("THREE_D_LOG_PATH")
    path = root / Path(configured_path or f"logs/{default_filename}")
    path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handlers = (logging.StreamHandler(), RotatingFileHandler(
        path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8",
    ))
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    try:
        yield path
    finally:
        for handler in handlers:
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(previous_level)


def summarize(value: Any) -> str:
    """Return a small structural summary without logging content or row values."""
    if isinstance(value, dict):
        return f"type=dict keys={','.join(sorted(map(str, value.keys()))[:20])}"
    if isinstance(value, (list, tuple)):
        return f"type={type(value).__name__} count={len(value)}"
    if isinstance(value, str):
        return f"type=str characters={len(value)}"
    return f"type={type(value).__name__}"


def log_node(name: str, node: Any):
    """Wrap a graph node with lifecycle logs that omit state contents."""
    def invoke(state):
        started = time.perf_counter()
        logger.info("event=node.started request=%s node=%s", request_log_id.get(), name)
        publish_stream_event({"kind": "node", "name": name, "status": "started"})
        try:
            update = node(state)
        except Exception as exc:
            logger.error(
                "event=node.failed request=%s node=%s elapsed_ms=%.1f error_type=%s",
                request_log_id.get(), name, (time.perf_counter() - started) * 1000, type(exc).__name__,
            )
            publish_stream_event({"kind": "node", "name": name, "status": "failed"})
            raise
        keys = ",".join(sorted(map(str, update.keys()))) if isinstance(update, dict) else "none"
        route = update.get("next_node") if isinstance(update, dict) else None
        logger.info(
            "event=node.completed request=%s node=%s elapsed_ms=%.1f update_fields=%s",
            request_log_id.get(), name, (time.perf_counter() - started) * 1000, keys,
        )
        publish_stream_event({"kind": "node", "name": name, "status": "completed", "route": route})
        return update
    return invoke


def invoke_tool_logged(tool: Any, tool_input: Any, *, agent: str = "direct") -> Any:
    """Invoke a LangChain tool with start/completion/failure audit events."""
    name = getattr(tool, "name", type(tool).__name__)
    fields = ",".join(sorted(map(str, tool_input.keys()))) if isinstance(tool_input, dict) else "unstructured"
    started = time.perf_counter()
    logger.info(
        "event=tool.started request=%s agent=%s tool=%s input_fields=%s",
        request_log_id.get(), agent, name, fields,
    )
    publish_stream_event({"kind": "tool", "agent": agent, "name": name, "status": "started"})
    try:
        result = tool.invoke(tool_input)
    except Exception as exc:
        logger.error(
            "event=tool.failed request=%s agent=%s tool=%s elapsed_ms=%.1f error_type=%s",
            request_log_id.get(), agent, name, (time.perf_counter() - started) * 1000, type(exc).__name__,
        )
        publish_stream_event({"kind": "tool", "agent": agent, "name": name, "status": "failed"})
        raise
    logger.info(
        "event=tool.completed request=%s agent=%s tool=%s elapsed_ms=%.1f result=%s",
        request_log_id.get(), agent, name, (time.perf_counter() - started) * 1000, summarize(result),
    )
    publish_stream_event({"kind": "tool", "agent": agent, "name": name, "status": "completed"})
    return result

