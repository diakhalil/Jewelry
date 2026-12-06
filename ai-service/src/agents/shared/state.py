"""Pydantic state shared by the supervisor graph and its specialist agents."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from ..validation.schemas import TrustedValidationInputs, ValidationCase, ValidationDecision


class AgentState(BaseModel):
    """Information passed between nodes during one SheCraft assistant turn."""

    question: str
    input_safe: bool = False
    guard_message: str | None = None
    thread_id: str = "default"
    conversation_history: list[dict[str, str]] = Field(default_factory=list)
    current_design: dict[str, Any] | None = None
    trusted_validation_inputs: TrustedValidationInputs | None = None
    focused_inventory_case: ValidationCase | None = None
    validation_decision: ValidationDecision | None = None
    inventory: list[dict[str, Any]] = Field(default_factory=list)
    materials: list[dict[str, Any]] = Field(default_factory=list)
    result: Any | None = None
    assembly: Any | None = None
    trace: list[dict[str, Any]] = Field(default_factory=list)
    use_local: bool = False
    response_mode: Literal["text", "image", "both"] = "text"
    requirements_brief: dict[str, Any] | None = None
    next_node: Literal[
        "jewelry_3d_agent",
        "rag_agent",
        "database_agent",
        "requirements_agent",
        "validation",
        "end",
    ] = "end"
