"""Bounded retries and safe diagnostics for individual provider invocations."""

from contextlib import contextmanager
from contextvars import ContextVar
import re
import time
from typing import Any

from .logging import logger, request_log_id


_request_budget: ContextVar[Any] = ContextVar("provider_request_budget", default=None)
_retry_pending: ContextVar[bool] = ContextVar("provider_retry_pending", default=False)
TRANSIENT_STATUSES = {500, 502, 503, 504}


class WorkflowBudgetExceeded(RuntimeError):
    """Stop additional model calls once a turn's time budget has elapsed."""


def provider_status(error: Exception) -> int | None:
    """Extract only a status code, including errors wrapped by LangChain."""
    current = error
    for _ in range(4):
        if type(current).__name__ in {"OutputParserException", "ValidationError", "GraphRecursionError"}:
            return None
        code = getattr(current, "status_code", None) or getattr(current, "code", None)
        if isinstance(code, int):
            return code
        match = re.search(r"(?:HTTP(?: status)?\s+|\):\s*|^)(400|401|403|404|408|429|500|502|503|504)\b", str(current), re.I)
        if match:
            return int(match[1])
        current = current.__cause__
        if current is None:
            break
    return None


def retry_pending() -> bool:
    return _retry_pending.get()


@contextmanager
def provider_request_budget():
    budget = {"deadline": time.monotonic() + 110, "calls": 0, "by_agent": {}}
    token = _request_budget.set(budget)
    try:
        yield
    finally:
        logger.info("event=provider.request_summary request=%s api_attempts=%s", request_log_id.get(), budget["calls"])
        for agent, calls in budget["by_agent"].items():
            logger.info("event=provider.agent_summary request=%s agent=%s api_attempts=%s", request_log_id.get(), agent, calls)
        _request_budget.reset(token)


def invoke_provider(runnable, messages, *, config=None):
    """Retry only a failed model call, without replaying tools or a workflow."""
    budget = _request_budget.get()
    for attempt in range(3):
        if budget is not None and time.monotonic() >= budget["deadline"]:
            raise WorkflowBudgetExceeded("The workflow time budget was exhausted before the next model call.")
        delay = 2 ** attempt
        can_retry = attempt < 2 and (budget is None or time.monotonic() + delay + 30 < budget["deadline"])
        token = _retry_pending.set(can_retry)
        started = time.perf_counter()
        if budget is not None:
            budget["calls"] += 1
            agent = (config or {}).get("metadata", {}).get("shecraft_agent", "supervisor")
            budget["by_agent"][agent] = budget["by_agent"].get(agent, 0) + 1
        try:
            result = runnable.invoke(messages, config=config)
        except Exception as error:
            status = provider_status(error)
            retry = can_retry and status in TRANSIENT_STATUSES
            logger.warning(
                "event=provider.attempt_failed request=%s attempt=%s http_status=%s error_type=%s retry=%s elapsed_ms=%.1f",
                request_log_id.get(), attempt + 1, status, type(error).__name__, retry,
                (time.perf_counter() - started) * 1000,
            )
            if not retry:
                raise
        else:
            return result
        finally:
            _retry_pending.reset(token)
        time.sleep(delay)
