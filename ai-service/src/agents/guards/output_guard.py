"""Validate and sanitize specialist output before it leaves the graph."""

from __future__ import annotations

import os
import re
from typing import Any


MAX_ANSWER_LENGTH = 8000
MAX_SOURCE_COUNT = 12
_API_KEY = re.compile(r"AIza[0-9A-Za-z_-]{20,}")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(?:api[_ -]?key|password|secret|authorization)\s*[:=]\s*[^\s,;]+"
)
_RAW_SQL = re.compile(
    r"(?is)^\s*(?:(?:```sql\s*)?)(?:SELECT\b.*\bFROM\b|INSERT\s+INTO|UPDATE\s+\w+\s+SET|"
    r"DELETE\s+FROM|DROP\s+TABLE|ALTER\s+TABLE|CREATE\s+TABLE)"
)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_ALLOWED_SOURCE_KINDS = {"text", "image", "database"}
_TRACE_FIELDS = {
    "stage", "tool", "status", "route", "next", "response_mode", "source_count",
    "tables", "row_count", "kind", "style", "gem", "shape", "component_count",
    "brief_status", "preference_count",
}


def sanitize_text(value: Any, limit: int = MAX_ANSWER_LENGTH) -> str | None:
    if not isinstance(value, str):
        return None
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value).strip()
    if not text:
        return None
    if len(text) > limit:
        text = text[:limit].rstrip()
    if _API_KEY.search(text) or _SECRET_ASSIGNMENT.search(text) or _EMAIL.search(text) or _RAW_SQL.search(text):
        return None
    for secret_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        secret = os.getenv(secret_name, "").strip()
        if secret and secret in text:
            return None
    return text


def sanitize_sources(sources: Any) -> list[dict[str, Any]]:
    """Keep only bounded, renderable citations and remove unsafe image URLs."""
    if not isinstance(sources, list):
        return []
    sanitized = []
    for source in sources[:MAX_SOURCE_COUNT]:
        if not isinstance(source, dict) or source.get("kind") not in _ALLOWED_SOURCE_KINDS:
            continue
        file_name = sanitize_text(source.get("file_name"), 240)
        if not file_name:
            continue
        excerpt = sanitize_text(source.get("excerpt") or source.get("text") or "", 1200) or ""
        item = {
            "label": sanitize_text(source.get("label"), 24) or "",
            "kind": source["kind"],
            "file_name": file_name,
            "excerpt": excerpt,
        }
        page_number = source.get("page_number")
        if isinstance(page_number, int) and page_number > 0:
            item["page_number"] = page_number
        image_id = sanitize_text(source.get("image_id"), 100)
        if image_id:
            item["image_id"] = image_id
        image_url = source.get("image_url")
        if isinstance(image_url, str) and image_url.startswith("/api/images/") and ".." not in image_url:
            item["image_url"] = image_url[:1000]
        score = source.get("score")
        if isinstance(score, (int, float)):
            item["score"] = score
        sanitized.append(item)
    return sanitized


def sanitize_trace(trace: Any) -> list[dict[str, Any]]:
    """Remove tool arguments and raw tool results from externally returned traces."""
    if not isinstance(trace, list):
        return []
    result = []
    for event in trace:
        if not isinstance(event, dict):
            continue
        safe_event = {key: event[key] for key in _TRACE_FIELDS if key in event}
        if safe_event:
            result.append(safe_event)
    return result[-50:]


def sanitize_data(value: Any, depth: int = 0) -> Any:
    """Bound customer brief data before returning or checkpointing it."""
    if depth > 6:
        return None
    if isinstance(value, str):
        return sanitize_text(value, 500) or "[redacted]"
    if isinstance(value, list):
        return [sanitize_data(item, depth + 1) for item in value[:50]]
    if isinstance(value, dict):
        return {
            key[:80]: sanitize_data(item, depth + 1)
            for key, item in list(value.items())[:80]
            if isinstance(key, str)
        }
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return None
