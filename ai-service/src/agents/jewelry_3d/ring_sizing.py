"""Read the customer's US ring size for the active preview."""

import re
from typing import Annotated, Any

from pydantic import Field, TypeAdapter, ValidationError


RingSize = Annotated[float, Field(ge=3, le=13, multiple_of=0.5, allow_inf_nan=False)]
_RING_SIZE = TypeAdapter(RingSize)
RING_SIZE_QUESTION = "What US ring size should I use? Choose a size from 3 to 13 in half-size increments."

_VALUE = r"(?P<value>[+-]?\d+(?:\.\d+)?)(?!\d|[.,]\d)(?P<half>\s*\u00bd|\s+1\s*/\s*2(?!\d))?"
_DIMENSION_UNITS = {"mm", "cm", "inch", "inches"}
_UNIT = r"(?:\s*(?P<unit>mm|cm|inch(?:es)?|us|uk|eu)\b)?"
_LABEL = (
    r"(?P<label>(?:(?P<system>us|uk|eu)\b\s*(?:(?:ring\s+)?size\b)?"
    r"|(?P<ring>ring\s+)?size\b))\s*(?:(?:to|is)\s+|[:=]\s*)?"
)
_AMBIGUOUS = r"(?P<alternative>\s*(?:or\b|[-\u2013/])\s*\d+(?:\.\d+)?|\s+\d+\s*/\s*\d+|\s*[\u00bc\u00be\u2150-\u215f])?"
_SIZE_MENTION = re.compile(r"\b" + _LABEL + _VALUE + _UNIT + _AMBIGUOUS, re.I)
_EXCLUSION = r"(?:not|instead of|anything but|do not use|don['\u2019]t use)\s+"
_EXCLUDED_MENTION = re.compile(r"\b" + _EXCLUSION + r"(?:a\s+)?$", re.I)
_CHANGE = r"(?:change|adjust|update)\s+(?:(?:my|the|its)\s+)?"
_SIZE_REPLY = re.compile(
    r"\s*(?:please\s+)?(?:(?:it['\u2019]s|it is|use|make it)\s+|" + _CHANGE + r")?"
    r"(?P<excluded>" + _EXCLUSION + r")?(?:" + _LABEL + r")?"
    + _VALUE + _UNIT + _AMBIGUOUS + r"(?:,?\s+please)?[.!]?\s*",
    re.I,
)
_NEW_RING = re.compile(r"\b(?:new|another|second)\s+(?:[\w-]+\s+){0,5}ring\b(?!\s+size\b)", re.I)
_CHANGE_RING_SIZE = re.compile(r"\b" + _CHANGE + r"(?:ring\s+)?size\b", re.I)


def _size_reply(question: str, current: dict[str, Any]) -> re.Match[str] | None:
    match = _SIZE_REPLY.fullmatch(question)
    if match is not None and (match["label"] or match["excluded"] or current.get("awaiting_ring_size")):
        return match
    return None


def is_ring_size_reply(question: str, design: dict[str, Any]) -> bool:
    """Recognize a sizing follow-up without intercepting general sizing questions."""
    return _size_reply(question, design) is not None


def saved_ring(question: str, current: dict[str, Any]) -> dict[str, Any]:
    """Use saved preferences only when the customer is continuing the same ring."""
    return current if current.get("kind") == "ring" and not _NEW_RING.search(question) else {}


def _supported_size(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return _RING_SIZE.validate_python(value)
    except ValidationError:
        return None


def _read_size(match: re.Match[str]) -> float | None:
    system = (match["system"] or "us").lower()
    unit = (match["unit"] or "us").lower()
    if match["alternative"] or system != "us" or unit != "us":
        return None
    value = match["value"]
    if match["half"]:
        if "." in value:
            return None
        value += ".5"
    return _supported_size(value)


def resolve_ring_size(question: str, current: dict[str, Any]) -> float | None:
    """Use a size from this request or carry it forward for the same ring."""
    reply = _size_reply(question, current) if current.get("kind") == "ring" else None
    if reply is not None:
        return None if reply["excluded"] else _read_size(reply)
    matches = [
        match for match in _SIZE_MENTION.finditer(question)
        if match["system"] or match["ring"] or (match["unit"] or "").lower() not in _DIMENSION_UNITS
    ]
    if matches:
        sizes = {_read_size(match) for match in matches if not _EXCLUDED_MENTION.search(question[:match.start()])}
        return next(iter(sizes)) if len(sizes) == 1 else None
    if _CHANGE_RING_SIZE.search(question):
        return None
    current = saved_ring(question, current)
    return _supported_size(current.get("ring_size", current.get("size")))
