"""Typed requirements tools using technical metadata and the Database Agent."""

import json
from pathlib import Path
from typing import Literal
from threading import Lock

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from .brief import Brief, Preference, inconsistencies

_TECHNICAL_FIELDS = {"styles", "diameters_mm", "lengths_inches", "cuts", "stone_counts", "lettering_styles", "cuts_for_birthstones", "birthstone_backings", "charm_shapes"}
_OPTIONS_PATH = Path(__file__).resolve().parents[4] / "FrontEnd" / "shecraft-frontend" / "src" / "config" / "jewelryOptions.json"


class CatalogEvidence(BaseModel):
    available: bool
    answer: str
    tables: list[str] = Field(default_factory=list)
    row_count: int = 0
    options: list[str] = Field(default_factory=list)


@tool
def check_required_fields(preferences: list[Preference]) -> dict:
    """Inspect explicit customer facts. Decide necessary missing inputs using the requested design and technical constraints."""
    brief = Brief(preferences=preferences)
    return {"supplied_fields": sorted({p.field for p in brief.preferences}), "validation_issues": inconsistencies(brief)}


@tool
def check_preference_consistency(preferences: list[Preference]) -> dict:
    """Validate positive amounts, explicit units, conflicting required values and exclusions without substituting catalog choices."""
    return {"issues": inconsistencies(Brief(preferences=preferences))}


@tool
def lookup_supported_options(jewelry_type: str = "", catalog: Literal["configurator", "materials", "stones", "charms"] = "configurator") -> dict:
    """Read static builder capabilities only. Live material, stone and charm facts require consult_database_agent."""
    if catalog != "configurator":
        return {"available": False, "required_tool": "consult_database_agent"}
    data = json.loads(_OPTIONS_PATH.read_text(encoding="utf-8"))
    capabilities = {kind: {key: value for key, value in fields.items() if key in _TECHNICAL_FIELDS} for kind, fields in data.items()}
    return {"technical_configuration": capabilities.get(jewelry_type, capabilities), "scope": "Builder capabilities only. This does not establish catalog availability, prices, stock, or customer preferences."}


def build_requirements_tools(model):
    from ..db_agent.agent import answer_database_question
    evidence = []
    lock = Lock()

    @tool
    def consult_database_agent(question: str) -> dict:
        """Delegate an explicit live catalog, stock or price question, or a request for catalog recommendations. Do not use this to verify facts the customer merely wants recorded in their design brief. Ask a combined question and use the returned evidence once."""
        if model is None:
            raise RuntimeError("A configured model is required for Database Agent delegation")
        with lock:
            if evidence:
                return {**evidence[0], "reused_evidence": True, "instruction": "Use the existing evidence. Do not repeat catalog delegation this turn. Leave unanswered facts unknown."}
            response = answer_database_question(question, model)
            result = CatalogEvidence(available=True, **response).model_dump()
            evidence.append(result)
            return result

    return [lookup_supported_options, consult_database_agent]


REQUIREMENTS_TOOLS = [lookup_supported_options]
