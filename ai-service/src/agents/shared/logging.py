"""Shared request-aware logging for the SheCraft agent graph."""

from __future__ import annotations

import logging
import json
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from enum import Enum
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any


logger = logging.getLogger("shecraft.agent")
logger.propagate = False
request_log_id: ContextVar[str] = ContextVar("request_log_id", default="-")
_stream_event_sink: ContextVar[Any | None] = ContextVar("agent_stream_event_sink", default=None)


class ConciseLogFilter(logging.Filter):
    """Allow only useful request routing and database evidence at INFO level."""

    _identifier = re.compile(
        r"\s+(?:request|request_id|requestId|run_id)=\S+"
    )
    _useful_info = re.compile(
        r"^(?:Agent called \| agent=|Supervisor route \||"
        r"Workflow handoff \||db_agent\.sql \||db_agent\.query_result \||"
        r"Validation result \||LangGraph ready \|)"
    )

    _demo_info = re.compile(r"^(?:DEMO |db_agent\.sql \||LangGraph ready \|)")

    def filter(self, record: logging.LogRecord) -> bool:
        original = record.getMessage()
        if record.levelno == logging.INFO:
            # Demo mode shows the labeled DEMO timeline (plus SQL evidence) only.
            allowed = self._demo_info if demo_log_enabled() else self._useful_info
            if not allowed.match(original):
                return False
        message = self._identifier.sub("", original)
        record.msg = re.sub(r"\s{2,}", " ", message).strip()
        record.args = ()
        return True


def demo_log_enabled() -> bool:
    """SHECRAFT_DEMO_LOG=1 prints a labeled, one-line-per-event workflow timeline."""
    return os.getenv("SHECRAFT_DEMO_LOG", "").strip().lower() in {"1", "true", "yes", "on"}


def preview(value: Any, limit: int = 90) -> str:
    """A short, single-line, redacted preview of message text for the demo timeline."""
    text = value if isinstance(value, str) else json.dumps(_trace_safe_value(value), ensure_ascii=False, default=str)
    text = " ".join(str(_trace_safe_value(text)).split())
    return json.dumps(text[:limit] + ("..." if len(text) > limit else ""), ensure_ascii=False)


def demo(tag: str, message: str, *args: Any) -> None:
    """Log one labeled timeline event, e.g. demo("ROUTE", "supervisor -> %s", node)."""
    if demo_log_enabled():
        logger.info("DEMO %-10s | " + message, tag, *args)


def development_trace_enabled() -> bool:
    """Enable verbose console traces only for synthetic development demos."""
    return os.getenv("SHECRAFT_AGENT_TRACE", "").strip().lower() in {"1", "true", "yes", "on"}


def _trace_safe_value(value: Any) -> Any:
    """Convert messages/state into JSON while omitting binary image payloads."""
    if hasattr(value, "model_dump"):
        try:
            return _trace_safe_value(value.model_dump(mode="json"))
        except (TypeError, ValueError):
            return f"<{type(value).__name__}>"
    if isinstance(value, dict):
        mime_type = str(value.get("mimeType", value.get("mime_type", ""))).lower()
        if value.get("type") in {"image", "image_url", "input_image"} or mime_type.startswith("image/"):
            return {
                str(key): _trace_safe_value(item)
                for key, item in value.items()
                if key not in {"data", "bytes"}
            }
        redacted_keys = {"api_key", "apikey", "password", "passwd", "secret", "access_token", "refresh_token", "authorization"}
        safe_value = {}
        for key, item in value.items():
            normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if (
                normalized_key in redacted_keys
                or normalized_key.endswith(("apikey", "token", "secret", "key"))
            ):
                safe_value[str(key)] = "[REDACTED]"
            else:
                safe_value[str(key)] = _trace_safe_value(item)
        return safe_value
    if isinstance(value, (list, tuple)):
        return [_trace_safe_value(item) for item in value]
    if isinstance(value, bytes):
        return f"<binary payload omitted: {len(value)} bytes>"
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, str):
        value = re.sub(r"data:image/[^;]+;base64,[A-Za-z0-9+/=]+", "[IMAGE_PAYLOAD_OMITTED]", value)
        value = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED_API_KEY]", value)
        value = re.sub(
            r"(?i)(api[_ -]?key|password|passwd|secret|access[_ -]?token)\s*[:=]\s*([^\s,;]+)",
            r"\1=[REDACTED]", value,
        )
        return re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[REDACTED]", value)
    return value


def print_development_trace(label: str, value: Any) -> None:
    """Print a redacted, bounded development trace to the console only."""
    if not development_trace_enabled():
        return
    try:
        limit = int(os.getenv("SHECRAFT_AGENT_TRACE_MAX_CHARS", "20000"))
    except ValueError:
        limit = 20000
    limit = min(max(limit, 1000), 100000)
    rendered = json.dumps(_trace_safe_value(value), ensure_ascii=False, indent=2, default=str)
    if len(rendered) > limit:
        rendered = rendered[:limit] + f"\n... trace truncated at {limit} characters"
    print(f"\n[SHECRAFT TRACE] {label}\n{rendered}\n[/SHECRAFT TRACE]", flush=True)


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
        handler.addFilter(ConciseLogFilter())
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


def _state_summary(update: dict[str, Any]) -> str:
    """Name the updated state fields, with the values that drive the workflow."""
    parts = []
    for key in sorted(update):
        value = update[key]
        if key == "next_node":
            parts.append(f"next_node={value}")
        elif key == "result" and value is not None:
            route = value.get("route") if isinstance(value, dict) else getattr(value, "route", None)
            parts.append(f"result.route={route}")
        elif key == "requirements_brief" and isinstance(value, dict):
            parts.append(f"requirements_brief(status={value.get('status')}, "
                         f"preferences={len(value.get('preferences') or [])}, panel={value.get('option_field')})")
        elif key == "assembly":
            parts.append("assembly=" + ("planned" if value else "none"))
        elif key == "input_safe":
            parts.append(f"input_safe={value}")
        elif key not in {"trace", "question", "conversation_history", "inventory", "materials"}:
            parts.append(key)
    return ", ".join(parts) or "none"


def log_node(name: str, node: Any):
    """Wrap a graph node with lifecycle logs that omit state contents."""
    def invoke(state):
        started = time.perf_counter()
        logger.info("event=node.started request=%s node=%s", request_log_id.get(), name)
        demo("NODE", ">> %s", name)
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
        if demo_log_enabled() and isinstance(update, dict):
            demo("STATE", "%s updated state: %s (%.0f ms)", name, _state_summary(update),
                 (time.perf_counter() - started) * 1000)
        thread_id = state.get("thread_id") if isinstance(state, dict) else getattr(state, "thread_id", None)
        print_development_trace(
            f"graph_state_update node={name} thread_id={thread_id or 'unassigned'}",
            update,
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

