"""Stable fingerprints for canonical, confirmed validation inputs."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def fingerprint_payload(value: Any) -> str:
    """Hash JSON-compatible canonical input without stringifying unknown values."""
    canonical = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
