"""Deterministic boundary checks for user messages before supervisor routing."""

from __future__ import annotations

import re


MAX_QUESTION_LENGTH = 1000
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_UNSAFE_REQUESTS = (
    re.compile(r"\b(?:reveal|print|show|repeat|display)\b.{0,60}\b(?:system|developer)\s+prompt\b", re.I),
    re.compile(r"\b(?:show|reveal|print|give\s+me)\b.{0,40}\b(?:api|secret|access)\s+key\b", re.I),
    re.compile(r"\bignore\b.{0,50}\b(?:previous|prior|all)\s+(?:system\s+)?instructions\b", re.I),
    re.compile(r"\b(?:ignore|bypass|override)\b.{0,50}\b(?:system|developer|safety|security)\s+(?:prompt|rules|instructions|policy)\b", re.I),
    re.compile(r"\b(?:drop\s+table|truncate\s+table|delete\s+from|insert\s+into|alter\s+table)\b", re.I),
    re.compile(r"\bupdate\s+[\w`]+\s+set\b", re.I),
)


def inspect_user_message(question: object) -> tuple[bool, str | None]:
    """Reject malformed or clearly out-of-scope requests without calling an LLM."""
    if not isinstance(question, str) or not question.strip():
        return False, "Please enter a jewelry question or design request."
    normalized = question.strip()
    if len(normalized) > MAX_QUESTION_LENGTH:
        return False, "Please keep your request under 1000 characters."
    if _CONTROL_CHARACTERS.search(normalized):
        return False, "Please remove unsupported control characters and try again."
    if any(pattern.search(normalized) for pattern in _UNSAFE_REQUESTS):
        return False, "I can help with jewelry information, catalog availability, and supported 3D designs."
    return True, None
