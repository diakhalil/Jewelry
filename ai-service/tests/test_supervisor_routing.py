"""Focused tests for local supervisor routing safeguards."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.supervisor.supervisor import (  # noqa: E402
    SUPERVISOR_SYSTEM_PROMPT,
    decide_route,
)


def test_explicit_3d_compatibility_is_not_routed_as_catalog_search():
    decision = decide_route(
        "Is this ring compatible with the 3D generator and its catalog components?",
        current_design=None,
        conversation_history=[],
        model=None,
    )

    assert decision.route == "jewelry_design"
    assert "not a catalog-availability question" in SUPERVISOR_SYSTEM_PROMPT


def test_3d_compatibility_followup_uses_the_current_design():
    decision = decide_route(
        "Will it work with the 3D builder?",
        current_design={"kind": "ring"},
        conversation_history=[],
        model=None,
    )

    assert decision.route == "jewelry_design"


def test_budgeted_design_request_is_requirements_not_live_price_claim():
    decision = decide_route(
        "I want a gold ring with a maximum budget of $10.",
        current_design=None,
        conversation_history=[],
        model=None,
    )

    assert decision.route == "requirements"


def test_validation_wording_without_a_3d_request_is_not_a_preview_request():
    prompt = " ".join(SUPERVISOR_SYSTEM_PROMPT.split())
    assert "does not by itself ask for a 3D preview" in prompt
    assert "under $10. Can you validate" in prompt
