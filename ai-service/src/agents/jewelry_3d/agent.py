from __future__ import annotations

import json
import inspect
import math
import os
import re
import uuid
from contextlib import asynccontextmanager
from functools import wraps
from queue import Queue
from pathlib import Path
from threading import Thread
from typing import Any, Literal

from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage
from pydantic import BaseModel, Field, field_validator, model_validator

from ..guards.input_guard import inspect_user_message
from ..guards.output_guard import sanitize_data, sanitize_sources, sanitize_text, sanitize_trace
from .logging import agent_logging, logger, request_log_id
from ..db_agent.agent import (
    ValidationDatabaseEvidenceInterface,
    answer_database_question,
    query_stone_color_hex,
)
from ..rag_agent.agent import answer_with_react, retrieve_and_answer
from ..requirements_agent.agent import update_requirements
from ..requirements_agent.intake.catalog import resolve_label
from ..shared.logging import demo, demo_log_enabled, invoke_tool_logged, preview, print_development_trace, stream_event_context
from ..shared.react import run_react_agent
from ..shared.state import AgentState
from ..shared.provider import provider_request_budget, provider_status
from ..supervisor.graph import build_assistant_graph
from ..supervisor.supervisor import decide_route
from .ring_sizing import RING_SIZE_QUESTION, RingSize, is_ring_size_reply, resolve_ring_size
from .integration_policy import full_validation_required, check_assembly, validation_case, validation_binding
from ..validation.supervisor_adapter import (
    complete_case_from_requirements_brief,
    focused_inventory_case_from_interpretation,
    focused_catalog_case_from_brief,
    focused_inventory_case_from_request,
    validate_supervisor_state,
)
from ..validation.agent import run_validation_agent
from ..validation.providers import (
    BackendPricingEvidenceProvider,
    DatabaseAgentEvidenceProvider,
    DatabaseEvidenceProvider,
    PricingEvidenceProvider,
    ThreeDAgentEvidenceProvider,
    ThreeDEvidenceProvider,
)
from ..validation.schemas import TrustedValidationInputs, ValidationCase

AI_SERVICE_ROOT = Path(__file__).resolve().parents[3]
DOTENV_PATHS = (AI_SERVICE_ROOT / ".env", AI_SERVICE_ROOT.parent / ".env")
for dotenv_path in DOTENV_PATHS:
    load_dotenv(dotenv_path, override=False)
for setting in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL", "REQUIREMENTS_MODEL", "OLLAMA_MODEL", "OLLAMA_HOST"):
    if os.getenv(setting, "").strip():
        continue
    for dotenv_path in DOTENV_PATHS:
        value = dotenv_values(dotenv_path).get(setting)
        if value and str(value).strip():
            os.environ[setting] = str(value).strip()
            break
if not os.getenv("GEMINI_API_KEY", "").strip() and os.getenv("GOOGLE_API_KEY", "").strip():
    os.environ["GEMINI_API_KEY"] = os.environ["GOOGLE_API_KEY"].strip()

PROJECT_ROOT = AI_SERVICE_ROOT.parent
MANIFEST_PATH = PROJECT_ROOT / "BackEnd" / "data" / "component_manifest.json"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


def _ring_diameter_from_brief(
    brief: dict[str, Any] | None, current_kind: str | None = None,
) -> float | None:
    """Return a customer-confirmed ring inner diameter from the requirements brief."""
    if not isinstance(brief, dict):
        return None
    preferences = brief.get("preferences") or []
    if isinstance(preferences, dict):
        preferences = [preferences]
    jewelry_type = next((
        str(item.get("value", "")).strip().casefold()
        for item in reversed(preferences)
        if isinstance(item, dict) and item.get("field") == "jewelry_type"
        and item.get("intent") != "excluded"
    ), "")
    if jewelry_type and jewelry_type != "ring":
        return None
    if not jewelry_type and current_kind != "ring":
        return None
    for preference in reversed(preferences):
        if not isinstance(preference, dict) or preference.get("field") != "measurement":
            continue
        if preference.get("intent") in {"excluded", "delegated"}:
            continue
        value = str(preference.get("value") or "")
        amount = preference.get("amount")
        unit = str(preference.get("unit") or "").strip().casefold()
        if amount is None:
            match = re.search(r"(?<!\d)(\d+(?:\.\d+)?)\s*(mm|millimet(?:er|re)s?|cm|centimet(?:er|re)s?|in|inches|inch)\b", value, re.I)
            if not match:
                continue
            amount, unit = float(match.group(1)), match.group(2).casefold()
        try:
            diameter = float(amount)
        except (TypeError, ValueError):
            continue
        if unit in {"cm", "centimeter", "centimeters", "centimetre", "centimetres"}:
            diameter *= 10
        elif unit in {"in", "inch", "inches"}:
            diameter *= 25.4
        elif unit not in {"mm", "millimeter", "millimeters", "millimetre", "millimetres"}:
            continue
        if math.isfinite(diameter) and 14.0 <= diameter <= 22.6:
            return diameter
    return None


def _ring_diameter_from_reply(message: str) -> float | None:
    match = re.search(r"(?<!\d)(\d+(?:\.\d+)?)\s*mm\b", message, re.I)
    if not match:
        return None
    diameter = float(match.group(1))
    return diameter if 14.0 <= diameter <= 22.6 else None


_GEM_PATTERNS = {
    "diamond": r"\bdiamonds?\b",
    "sapphire": r"\bsapphires?\b",
    "ruby": r"\brub(?:y|ies)\b",
    "emerald": r"\bemeralds?\b",
}
_METAL_PATTERNS = {
    "rose-gold": r"\brose gold\b",
    "silver": r"\b(?:silver|sterling)\b",
    "gold": r"\bgold\b",
}


def _requirements_handoff(result: "InterpretationResult", missing: list[str], draft: dict[str, Any]) -> "InterpretationResult":
    """Hand an unfinished design to the Requirements agent, which asks with catalog-backed options."""
    return result.model_copy(update={
        "route": "clarification", "design": None, "draft": draft, "answer": None,
        "missing_fields": missing, "options": [], "count_options": [], "handoff": "requirements",
        # Shown only if the Requirements agent cannot run again this turn.
        "clarification": "Please choose your " + ", ".join(f.replace("_", " ") for f in missing) + ".",
    })


def _requirements_ran(state: dict[str, Any] | Any) -> bool:
    """The Requirements agent runs at most once per turn, which bounds handoffs."""
    trace = state.get("trace", []) if isinstance(state, dict) else state.trace
    return any(event.get("stage") == "requirements.agent" for event in trace)


def _intake_in_progress(state: dict[str, Any], current: dict[str, Any] | None) -> bool:
    """True while the customer is still describing a new design (no ready brief, no confirmed design)."""
    brief = state.get("requirements_brief")
    return (not isinstance(brief, dict) or brief.get("status") != "ready") and not _accepted_valid_design(current)


def _accepted_valid_design(current: dict[str, Any] | None) -> bool:
    accepted = _accepted_current_design(current)
    if not accepted:
        return False
    try:
        CandidateJewelryDesign.model_validate(accepted)
    except ValueError:
        return False
    return True


def _normalize_choice_text(value: Any) -> str:
    return re.sub(r"[\s_-]+", " ", str(value or "")).casefold().strip()


def _customer_text(state: dict[str, Any]) -> str:
    """Text the customer actually supplied: this turn, earlier turns, and the accepted brief."""
    parts = [state.get("question", "")]
    parts.extend(
        item.get("content", "") for item in state.get("conversation_history") or []
        if isinstance(item, dict) and item.get("role") == "user"
    )
    brief = state.get("requirements_brief")
    preferences = brief.get("preferences") if isinstance(brief, dict) else None
    if isinstance(preferences, dict):
        preferences = [preferences]
    parts.extend(
        str(item.get("value") or "") for item in preferences or []
        if isinstance(item, dict) and item.get("intent") not in {"excluded", "delegated"}
    )
    return " \n ".join(_normalize_choice_text(part) for part in parts)


def _accepted_current_design(current: dict[str, Any] | None) -> dict[str, Any]:
    """A saved design counts as customer-confirmed only when it is not an unfinished draft."""
    # Clarification and rejection drafts always carry one of these markers.
    if not isinstance(current, dict) or current.get("pending_3d_field") or any(
        key in current for key in ("_requires_full_validation", "_pending_design_changes")
    ):
        return {}
    return current


def _ungrounded_design_choices(
    design: CandidateJewelryDesign, state: dict[str, Any], current: dict[str, Any] | None,
) -> list[str]:
    """Return metal/gem fields the model filled in without a customer choice."""
    text = _customer_text(state)
    accepted = _accepted_current_design(current)
    missing = []
    accepted_metal = accepted.get("metal")
    metal_text = text if design.metal == "rose-gold" else re.sub(_METAL_PATTERNS["rose-gold"], " ", text)
    if design.metal != accepted_metal and not re.search(_METAL_PATTERNS[design.metal], metal_text):
        missing.append("metal")
    accepted_gems = {accepted.get("gem"), *(accepted.get("stone_gems") or [])}
    gems = {gem for gem in (design.gem, *design.stone_gems) if gem and gem != "none"}
    if any(gem not in accepted_gems and not re.search(_GEM_PATTERNS[gem], text) for gem in gems):
        missing.append("gem")
    return missing


def _customer_chose_color(color: str, state: dict[str, Any]) -> bool:
    label = _normalize_choice_text(color)
    accepted = _accepted_current_design(state.get("current_design"))
    if label and label == _normalize_choice_text(accepted.get("gemstone_color")):
        return True
    return bool(label) and re.search(rf"(?<!\w){re.escape(label)}(?!\w)", _customer_text(state)) is not None


def _sanitized_provider_error(error: Exception, secret: str | None = None) -> str:
    message = str(error)
    if secret:
        message = message.replace(secret, "[REDACTED]")
    message = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED]", message)
    message = re.sub(r"(?i)(api[_ -]?key[=:]\s*)\S+", r"\1[REDACTED]", message)
    return message.replace("\n", " ")[:300]


class AssistantWorkflowError(RuntimeError):
    """A safe request failure, including non-provider workflow errors."""


class LLMUnavailableError(AssistantWorkflowError):
    """A provider failure that must stop the workflow."""


def _provider_failure(error: Exception) -> tuple[str, str]:
    """Classify provider errors without returning their potentially sensitive text."""
    text = str(error).casefold()
    code = provider_status(error)
    if type(error).__name__ in {"OutputParserException", "ValidationError"}:
        return "structured_output_validation", "The assistant produced an invalid structured result. Please retry or clarify the unsupported design parameters."
    if type(error).__name__ == "GraphRecursionError":
        return "workflow_iteration_limit", "The assistant reached its bounded reasoning limit before finishing this request."
    if type(error).__name__ == "WorkflowBudgetExceeded":
        return "workflow_time_budget", "The assistant reached its request time budget. Your saved preferences remain available for a retry."
    if code == 429 or any(term in text for term in ("resource_exhausted", "quota", "rate limit", "429")):
        return "quota_or_rate_limit", "The LLM provider's quota or rate limit was reached. Check the project's usage limits."
    if code in (401, 403) or any(term in text for term in ("api_key_invalid", "api key expired", "api key not valid", "permission_denied", "unauthenticated")):
        return "authentication_or_permission", "The LLM provider rejected authentication or access. Check the configured key and its restrictions."
    if code == 404 or "model" in text and any(term in text for term in ("not found", "not supported", "404")):
        return "model_unavailable", "The configured LLM model is unavailable. Check the model name and project access."
    if code in (500, 502, 503, 504):
        return "provider_unavailable", "The LLM provider is temporarily unavailable. Retry after the service recovers."
    if "deadline" in text and "too short" in text:
        return "invalid_timeout_configuration", "The LLM request timeout is below the provider's minimum. Update the assistant's timeout configuration."
    if any(term in text for term in ("timeout", "timed out", "connection", "network")):
        return "network", "The LLM provider could not be reached. Check the network and retry."
    return "provider_or_workflow_error", "The assistant could not finish this request. Check the provider and workflow logs using the request ID."


THREE_D_SYSTEM_PROMPT = """
You are the SheCraft 3D Configuration subagent.
You receive a current candidate design and live inventory data. Use ReAct reasoning:
1. Think about what is missing or unsupported.
2. Select only the LangChain tools that are necessary.
3. Observe tool evidence.
4. Continue or finish with a validated configuration.

Available tools:
- consult_database_agent: live catalog recommendations, prices, inventory and budget evidence.
- consult_rag_agent: jewelry knowledge and style guidance from the existing RAG Agent.
- component_3d_library_lookup
- modular_3d_assembly_planner
- material_gem_appearance_mapper

Tool inputs use a validated design object. Use exact values from the approved component manifest, live inventory, and customer's saved brief:
- kind: ring or bracelet
- style: solitaire, aurora, tennis, or plain
- metal: gold, silver, or rose-gold
- gem: diamond, sapphire, ruby, emerald, or none
- stone_gems: for Aurora Band only, the selected gemstone for each stone position in left-to-right order
- stone_colors: for Aurora Band only, the selected MySQL color for each gemstone position in left-to-right order
- stone_color_hexes: resolved MySQL colorHex values for the selected Aurora stone/color pairs
- gemstone_shape: any shape supported by the approved setting component and renderer schema.
- diamond_color: white, pink, blue, yellow, or green. Catalog display labels must not be passed as renderer identifiers without an approved mapping or an explicit customer choice.
For Aurora Band, use exactly three stones. Map stone, side_stone_1, and side_stone_2 from the accepted brief to stone_gems in left-to-right order. Map stone_color_1, stone_color_2, and stone_color_3 to stone_colors in the same order. Each position's gemstone and color is independently selected from the current MySQL options. Do not ask for or infer a stone count. Set gem to Stone 1 as the primary gem. Preserve these canonical values when calling tools; do not substitute display labels.
Never call a tool by keyword matching or a fixed request pattern. Never invent component IDs, asset paths, inventory, dimensions, or PBR values.
Only assembly configurations derived from component-manifest evidence and inventory may proceed to Blender.
For a requested catalog recommendation or budget check, consult the Database Agent before selecting a design. Preserve budget, lab-grown origin and all other customer constraints in draft. Do not claim affordability, availability or a catalog match without its evidence. A renderer preview does not establish a product's price or gemstone origin. If the evidence cannot support the requested recommendation, ask for clarification instead of generating an invented recommendation. Use RAG for relevant knowledge, not live prices or inventory.
Set validation_mode="complete" for a purchase recommendation, a budget-constrained design or a request for full design validation. Use validation_mode="preview" only for a geometry preview or its revisions without purchase/budget approval. The server invokes Validation and withholds generation when complete validation is not approved. Never reduce the requested validation scope to obtain a preview.
An explicitly requested geometry-only preview without a budget or purchase recommendation uses validation_mode="preview". A named catalog style alone does not request purchase validation: use its approved manifest mapping. Count, metal and color revisions of that geometry-only preview retain preview scope. Do not add catalog or purchase validation merely because a style has a storefront name.
After a failed component lookup, correct its design and obtain successful lookup evidence before assembly. Pass the returned approved component records to the planner; do not invent replacements. A recoverable tool error requires corrected inputs or clarification, never a claim of success.
Renderer limits come from the supplied schema and cross-field validator rules, not the catalog. For an unsupported parameter, clarify that technical constraint and suggest valid alternatives using those rules; do not consult the Database or RAG Agents to determine renderer limits. After a renderer schema rejection, submit clarification directly when those rules already resolve the issue. Preserve the existing preview and unrelated customer choices while awaiting a supported revision.
Use RAG for genuine jewelry knowledge or supporting evidence absent from the supplied technical inputs. If retrieval is unavailable, never invent retrieved facts or citations. When retrieval is required, submit clarification explaining the missing evidence; otherwise continue using verified technical inputs. Retrieval failure cannot relax commercial validation or establish approval.
For preview-only appearance edits, use the renderer and manifest, not commercial inventory. Color does not change gemstone identity. Preserve the existing gem, count, style and size unless the customer explicitly changes those fields. Never infer a different gemstone from its color or substitute stock alternatives without consent.
For a count-only revision, suggest counts valid for the unchanged current design. Do not offer a different style, metal, color or sizing as a count alternative when the customer requested everything else unchanged.
Supply numerical count alternatives in count_options, validated against the unchanged design. Rejected changes recorded in _pending_design_changes are not accepted preferences; the top-level current design remains the last valid configuration. Physical gemstone count is zero when gem is none, regardless of an internal count placeholder. Celeste Solitaire has one center stone and no count question. Aurora Band has exactly three individually selected gems and no count question. Tennis Horizon asks the customer to select a count from 4 through 8 and uses one selected gemstone for the whole row.
Honor the customer's exact selection from the Available options panel. For a visual gemstone color, preserve gem identity and use the matching colorHex from MySQL. For Aurora, map each selected stone_color_N to the corresponding entry in stone_colors and resolve each selected gem/color/cut row into stone_color_hexes in the same position order. The appearance mapper applies each color only to its matching stone. Never replace a selected color with a fixed palette default. For other styles, use gemstone_color and gemstone_color_hex as the single selected color.
Return clarification if required fields or compatible components are unavailable.
Preserve unchanged parameters for follow-up modifications.
Preserve storefront style names in the brief. Resolve named storefront styles only through catalog_style_mappings in the approved manifest. Preserve every supported selected metal, gemstone, color, cut, size, measurement and count. Map the accepted gemstone cut to gemstone_shape exactly (Round to round, Princess to princess, Oval to oval, Pear to pear); do not fall back to round when the brief contains a cut. Use separate style-specific builders: Celeste Solitaire is one elevated center stone, Aurora Band is a graceful swept band with exactly three graduated stones using the exact ordered stone_gems choices, and Tennis Horizon is a refined row with the customer-selected 4–8 matching stones. Use all shape and dimension values accepted by the component manifest and renderer schema; do not impose narrower demo defaults. A subsequent count change edits only that count unless the customer changes another choice. Never substitute a component or search for an identical finished product as a prerequisite for custom-design validation. A physical inner diameter in mm is distinct from a US ring size; use the exact diameter directly when supplied, and never invent a conversion or mapping.
Use the saved brief and current design to resolve follow-ups and accepted choices. A direct request to generate, make, or create the preview's ring or bracelet authorizes rendering a supported design. Do not ask for another confirmation or ask again for a recorded choice. If a tool rejects an argument, correct its schema representation using the reported field path. Ask the customer only for a genuinely missing choice or consent to a technically different design.
When the Supervisor hands off a ready Requirements brief from an active jewelry-design conversation, prepare the 3D preview automatically. The customer's last message may be only the final short option selection; the handoff and ready brief authorize the preview. Ask only for a renderer field that is genuinely absent.
Every ring needs a customer-chosen band metal and either a US ring size from 3 to 13 in half-size increments or a confirmed inner diameter in millimeters. If the accepted Requirements brief contains a measurement in mm, use it directly and never ask a second size question or request a US size.
Extract customer choices from the request, saved brief, and history. Saved selections apply to revisions of the same design. When a field is present in the accepted requirements brief, use that exact customer choice over a conflicting value in an older current_design; never keep a stale metal, gemstone, cut, style or size. If the brief has a ring measurement in mm, use that exact value as ring_inner_diameter_mm; it is a physical dimension, not a converted US ring size.
Ask for each missing choice in a focused clarification and save the other choices in the draft.
Identify the next choice with its canonical field name as the first missing_fields entry. For a missing or invalid US size, use ring_size. Include compatible renderer options for missing metal or color, with Gold first if offered and no metal preference has been stated.
Never default the band metal or color to gold, the style to plain, or the ring size to a preset value.
A plain band requires an explicit plain or no-stone request. Use a style implied by a gemstone only when exactly one approved style supports it.
Wait for the required ring choices before calling ring tools. Collect new choices for a new ring.
For a bracelet, use a confirmed inner diameter within 50-80 mm. If absent, use the standard 60 mm only for an explicitly requested geometry preview outside complete validation. For custom-design validation or a sizing ambiguity, ask for the confirmed diameter. Keep the preview default out of confirmed requirements and validation evidence. Clarify any explicitly requested unsupported diameter. When a non-diamond gemstone is supported only by solitaire and no style was requested, use solitaire for that preview.
Use the selected shape, gemstone size, band width, band thickness, prong count, color, metal, style and size when constructing the preview. If a value falls outside the renderer schema or component manifest, preserve it and ask for the nearest supported alternative; do not silently substitute defaults.
For Aurora, require all three saved stone_gems and stone_colors positions before planning; its count is fixed at three. Celeste has exactly one stone and no count question. Tennis requires the customer's explicit count from 4 through 8 and one gemstone choice shared by every setting. Omit stone_count for a stone-free design.
An unavailable LLM must stop the request with an explicit failure. Never substitute a locally inferred design for LLM reasoning.
Never expose API keys or secrets in tool inputs, traces, answers, or logs.
Never call geometry tools for unsupported geometry or ambiguous sizing. Preserve any ambiguous size in draft and ask for its sizing system. Return route="clarification" with design=null and all supplied preferences in draft when anything required is missing or unsupported. Only put a fully valid renderable CandidateJewelryDesign in design. A rejected tool input is evidence to request clarification, not a reason to try the same invalid design with another tool. Do not claim a model is generated, since Blender runs downstream after validation.
Return the final result using the InterpretationResult schema. Use route="configuration" only when
the requested design is supported and its assembly is validated; otherwise return a clarification.
At the end of the ReAct turn, return exactly one JSON object (no Markdown or surrounding prose)
with this shape: {"route":"clarification","answer":null,"sources":[],"response_mode":null,
"design":null,"draft":null,"options":[],"missing_fields":[],"clarification":"...",
"tool_calls":[]}. Use the existing InterpretationResult and CandidateJewelryDesign field names.
Set unused optional values to null or their empty-list defaults; never invent a design value to
make the JSON complete.
"""


class CandidateJewelryDesign(BaseModel):
    kind: Literal["ring", "bracelet"]
    style: Literal["solitaire", "aurora", "tennis", "plain"]
    metal: Literal["gold", "silver", "rose-gold"]
    gem: Literal["diamond", "sapphire", "ruby", "emerald", "none"]
    stone_gems: list[Literal["diamond", "sapphire", "ruby", "emerald"]] = Field(default_factory=list, max_length=3)
    stone_colors: list[str] = Field(default_factory=list, max_length=3)
    stone_color_hexes: list[str] = Field(default_factory=list, max_length=3)
    gemstone_shape: Literal["round", "oval", "princess", "pear"] = "round"
    gemstone_size_mm: float = Field(default=5.3, ge=4.0, le=12.0)
    band_width_mm: float = Field(default=2.0, ge=1.5, le=8.0)
    band_thickness_mm: float = Field(default=2.5, ge=1.0, le=3.5)
    prong_count: int = Field(default=4, ge=4, le=6)
    stone_count: int | None = Field(default=None, ge=1, le=32)
    diamond_color: Literal["white", "pink", "blue", "yellow", "green"] | None = None
    gemstone_color: str | None = Field(default=None, min_length=1, max_length=80)
    gemstone_color_hex: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    ring_size: RingSize | None = None
    ring_inner_diameter_mm: float | None = Field(default=None, ge=14.0, le=22.6)
    bracelet_diameter_mm: float | None = Field(default=None, ge=50.0, le=80.0)

    @model_validator(mode="after")
    def validate_kind(self) -> "CandidateJewelryDesign":
        if self.prong_count not in {4, 6}:
            raise ValueError("prong_count must be 4 or 6")
        if self.kind == "ring" and self.ring_size is None and self.ring_inner_diameter_mm is None:
            raise ValueError("A ring size or confirmed inner diameter is required for a ring")
        if self.kind == "bracelet" and self.bracelet_diameter_mm is None:
            raise ValueError("bracelet_diameter_mm is required for a bracelet")
        if self.style == "aurora" and self.stone_gems:
            self.gem = self.stone_gems[0]
        if self.style == "plain" and self.gem != "none":
            raise ValueError("plain jewelry cannot include a gemstone")
        if self.style == "aurora" and self.gem == "none":
            raise ValueError("Aurora Band requires gemstones; choose Plain for a stone-free band")
        if self.style == "solitaire" and self.gem != "none":
            self.stone_count = 1
            self.stone_gems = [self.gem]
        if self.style == "tennis" and self.gem != "none":
            if self.stone_count not in {4, 5, 6, 7, 8}:
                raise ValueError("Tennis Horizon requires a customer-selected count from 4 through 8")
            self.stone_gems = [self.gem]
        if self.style == "aurora" and self.gem != "none":
            self.stone_count = 3
            if len(self.stone_gems) != 3:
                raise ValueError("Aurora Band requires a selected gem for each of its three stone positions")
            if len(self.stone_colors) != 3:
                raise ValueError("Aurora Band requires a selected color for each of its three gemstone positions")
            if self.stone_color_hexes and len(self.stone_color_hexes) != 3:
                raise ValueError("Aurora Band requires colorHex evidence for all three gemstone positions")
            self.gem = self.stone_gems[0]
            # Aurora uses one color per stone position; discard any legacy
            # shared color so it cannot overwrite those independent choices.
            self.gemstone_color = None
            self.gemstone_color_hex = None
            self.diamond_color = None
        if self.style != "aurora" and self.gem == "diamond" and not (self.diamond_color or self.gemstone_color):
            raise ValueError("A diamond color must be explicitly selected")
        if self.style != "aurora" and "diamond" in self.stone_gems and not (self.diamond_color or self.gemstone_color):
            raise ValueError("A diamond color must be explicitly selected for the selected stones")
        if self.gemstone_color_hex and not self.gemstone_color:
            raise ValueError("A catalog gemstone color label is required with its colorHex")
        if self.gem == "none" and (self.gemstone_color or self.gemstone_color_hex or self.diamond_color):
            raise ValueError("A stone-free design cannot carry a gemstone color")
        if self.gem == "none" and self.stone_gems:
            raise ValueError("stone-free designs cannot carry stone_gems")
        if self.gem == "none" and self.stone_count is not None:
            raise ValueError("stone-free designs must not carry a stone count")
        if self.gem != "none" and self.stone_count is None:
            raise ValueError("stone_count must be explicitly confirmed for a gemstone design")
        return self


class ComponentReference(BaseModel):
    component_id: str
    asset_path: str
    geometry_type: str


class ComponentTransform(BaseModel):
    component_id: str
    position_mm: list[float]
    rotation_deg: list[float]
    scale: list[float]
    parent_id: str | None = None
    attachment_point: str | None = None


class MaterialProperties(BaseModel):
    name: str
    color: list[float]
    metallic: float
    roughness: float
    ior: float
    transmission: float


class AssemblyConfiguration(BaseModel):
    units: Literal["millimeters"] = "millimeters"
    ring_size: RingSize | None = None
    ring_inner_diameter_mm: float | None = None
    bracelet_diameter_mm: float | None = None
    band_width_mm: float
    band_thickness_mm: float
    gemstone_size_mm: float
    transforms: list[ComponentTransform]
    metal_material: MaterialProperties
    gemstone_material: MaterialProperties | None = None
    gemstone_materials: list[MaterialProperties] = Field(default_factory=list)


class InterpretationResult(BaseModel):
    route: Literal["knowledge", "database", "requirements", "configuration", "clarification"]
    validation_mode: Literal["preview", "complete"] = "preview"
    answer: str | None = None
    sources: list[dict[str, Any]] = Field(default_factory=list)
    response_mode: Literal["text", "image", "both"] | None = None
    design: CandidateJewelryDesign | None = None
    draft: dict[str, Any] | None = None
    options: list[str] = Field(default_factory=list)
    count_options: list[int] = Field(default_factory=list)
    requested_gemstone_color: str | None = Field(default=None,
        description="Exact customer-selected visual color label from the available catalog options.")
    missing_fields: list[str] = Field(default_factory=list)
    clarification: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    handoff: Literal["requirements"] | None = Field(default=None,
        description="Set by the server only: a customer choice is missing, so the Requirements agent asks for it.")

    @model_validator(mode="before")
    @classmethod
    def keep_incomplete_configuration_in_draft(cls, values):
        if isinstance(values, dict) and values.get("route") == "clarification" and isinstance(values.get("design"), dict):
            values = {**values, "draft": {**values["design"], **(values.get("draft") or {})}, "design": None}
        return values


def _parse_final_interpretation(messages: list[Any]) -> InterpretationResult:
    """Validate final ReAct JSON locally; Gemini models may reject a structured-output prefill turn."""
    final_message = messages[-1] if messages else None
    if not isinstance(final_message, AIMessage) or final_message.tool_calls:
        raise RuntimeError("3D ReAct agent did not return a final interpretation message.")
    content = final_message.content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(getattr(block, "text", None), str):
                parts.append(block.text)
            else:
                raise RuntimeError("3D ReAct agent returned unsupported final content.")
        content = "".join(parts)
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("3D ReAct agent returned an empty final interpretation.")
    text = content.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].strip()
        if text[:4].casefold() == "json":
            text = text[4:].lstrip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        # Accept a single schema-checked JSON object wrapped in short provider
        # prose, without trusting or returning that surrounding prose.
        decoder = json.JSONDecoder()
        payload = None
        for offset, character in enumerate(text):
            if character != "{":
                continue
            try:
                payload, _end = decoder.raw_decode(text[offset:])
            except json.JSONDecodeError:
                continue
            try:
                return InterpretationResult.model_validate(payload)
            except (TypeError, ValueError):
                continue
        else:
            raise RuntimeError("3D ReAct agent returned invalid InterpretationResult JSON.") from None
    try:
        return InterpretationResult.model_validate(payload)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("3D ReAct agent returned invalid InterpretationResult JSON.") from exc


class SpecialistQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


class SpecialistEvidence(BaseModel):
    answer: str
    sources: list[dict[str, Any]] = Field(default_factory=list)


class DesignToolInput(BaseModel):
    design: CandidateJewelryDesign


class AssemblyPlannerToolInput(BaseModel):
    design: CandidateJewelryDesign
    components: list[dict[str, Any]]


def unsupported_template_fields(design: CandidateJewelryDesign) -> list[str]:
    """The Blender generator now accepts every bounded value in the design schema."""
    return []


def load_manifest() -> dict[str, Any]:
    if not MANIFEST_PATH.is_file():
        raise RuntimeError(f"Approved component manifest is missing: {MANIFEST_PATH}")
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _named_storefront_style(text: str, manifest: dict[str, Any]) -> tuple[str, str] | None:
    """Resolve a near spelling such as "celestial" to (storefront label, renderer style)."""
    mappings = {
        label: style for label, style in manifest.get("catalog_style_mappings", {}).items()
        if isinstance(label, str)
    }
    # Whole sentences are scanned, so ignore short words such as "band" or "ring".
    label = resolve_label(text, list(mappings), min_word=5)
    return (label, mappings[label]) if label else None


def _pending_style_clarification(
    question: str, current: dict[str, Any], manifest: dict[str, Any],
    history: list[dict[str, Any]] | None = None,
) -> InterpretationResult | None:
    """Reject unsupported short style answers before an LLM can accept them."""
    if current.get("pending_3d_field") != "style":
        return None
    text = question.casefold().strip()
    kind = current.get("kind", "ring")
    band_styles = {
        style
        for component in manifest.get("components", [])
        if component.get("role") == "band" and kind in component.get("supported_kinds", [])
        for style in component.get("supported_styles", [])
    }
    renderer_styles = {
        style for component in manifest.get("components", [])
        for style in component.get("supported_styles", [])
    }
    positive_styles = [style for style in renderer_styles if re.search(rf"\b{re.escape(style)}\b", text)]
    positive_styles.extend(
        renderer_style
        for label, renderer_style in manifest.get("catalog_style_mappings", {}).items()
        if isinstance(label, str) and label.casefold() in text
    )
    if resolved := _named_storefront_style(question, manifest):
        positive_styles.append(resolved[1])
    if any(
        style in band_styles and not re.search(
            rf"\b(?:not|never|don't|dont|do not)\s+(?:want\s+)?{style}\b", text
        )
        for style in positive_styles
    ):
        return None
    asks_for_alternatives = bool(re.search(
        r"\b(?:other|another|alternative|alternatives|options|choices|instead|rather|halo)\b|"
        r"\b(?:don't|dont|do not)\s+want\b", text
    ))
    if not asks_for_alternatives and len(text.split()) > 4:
        return None

    gem = str(current.get("gem", "none")).casefold()
    compatible = set(band_styles)
    if gem != "none":
        gem_styles = {
            style
            for component in manifest.get("components", [])
            if component.get("role") == "gemstone" and gem in component.get("supported_materials", [])
            for style in component.get("supported_styles", [])
        }
        compatible &= gem_styles
        compatible.discard("plain")
    else:
        compatible &= {"plain"}
    excluded_pattern = r"\b(?:not|never|don't|dont|do not)\s+(?:want\s+)?(solitaire|aurora|tennis|plain)\b"
    excluded = set(re.findall(excluded_pattern, text))
    for message in history or []:
        if isinstance(message, dict) and message.get("role") == "user":
            excluded.update(re.findall(excluded_pattern, str(message.get("content", "")).casefold()))
    alternatives = sorted(compatible - excluded)
    supported = ", ".join(sorted(band_styles)) or "no styles"
    if alternatives:
        clarification = (
            f"That style isn't supported by the 3D designer. It supports {supported}. "
            f"With the current {gem} gemstone, the compatible style is "
            f"{', '.join(alternatives)}. Which supported style would you like?"
        )
    elif gem != "none" and compatible - excluded:
        clarification = (
            f"That style isn't supported by the 3D designer, which supports {supported}. "
            f"With {gem}, the only compatible style is solitaire. To choose another style, "
            "you would need to change the gemstone or remove it. What would you prefer?"
        )
    elif gem != "none":
        previously_available = sorted(compatible)
        available_description = ", ".join(previously_available) if previously_available else "none"
        clarification = (
            f"That style isn't supported. The renderer supports {supported}; with {gem}, "
            f"the compatible style options are {available_description}, and you've ruled "
            "those out. Change the gemstone or clear it to explore other compatible styles. "
            "What would you like to change?"
        )
    else:
        clarification = f"That style isn't supported by the 3D designer. It supports {supported}. Which would you like?"
    return InterpretationResult(
        route="clarification", draft=current, missing_fields=["style"],
        clarification=clarification, options=alternatives,
    )


def _compatible_components(design: CandidateJewelryDesign) -> list[dict[str, Any]]:
    requested_gems = set(design.stone_gems or ([design.gem] if design.gem != "none" else []))
    return [
        component for component in load_manifest()["components"]
        if design.kind in component["supported_kinds"]
        and design.style in component["supported_styles"]
        and (design.gem != "none" or component["role"] == "band")
        and (requested_gems.issubset(set(component["supported_materials"]))
             if component["role"] == "gemstone" else design.metal in component["supported_materials"])
    ]


def lookup_components(design: dict[str, Any]) -> list[dict[str, Any]]:
    logger.info("Component lookup started | request=%s step=3d.component_lookup.started", request_log_id.get())
    matches = _compatible_components(CandidateJewelryDesign.model_validate(design))
    if not matches:
        raise ValueError("No approved component supports the requested configuration")
    logger.info(
        "Component lookup complete | request=%s step=3d.component_lookup.completed components=%s",
        request_log_id.get(), ",".join(component["component_id"] for component in matches),
    )
    return matches


def plan_assembly(design: dict[str, Any], components: list[dict[str, Any]]) -> AssemblyConfiguration:
    logger.info("Assembly planner started | request=%s step=3d.assembly_planner.started", request_log_id.get())
    parsed = CandidateJewelryDesign.model_validate(design)
    requested_ids = {component.get("component_id") for component in components}
    approved = {
        component["role"]: component["component_id"]
        for component in _compatible_components(parsed)
        if component["component_id"] in requested_ids
    }
    stone_bearing = parsed.gem != "none"
    required_roles = {"band", "setting", "gemstone"} if stone_bearing and parsed.style != "plain" else {"band"}
    if missing := required_roles - approved.keys():
        raise ValueError(f"Missing approved components for: {', '.join(sorted(missing))}")
    if parsed.kind == "ring":
        if parsed.ring_inner_diameter_mm is not None:
            radius_mm = parsed.ring_inner_diameter_mm / 2 + 1.0
        else:
            assert parsed.ring_size is not None
            radius_mm = (11.63 + 0.8128 * parsed.ring_size) / 2 + 1.0
    else:
        assert parsed.bracelet_diameter_mm is not None
        radius_mm = parsed.bracelet_diameter_mm / 2 + 1.7

    band_id = approved["band"]
    transforms = [
        ComponentTransform(
            component_id=band_id,
            position_mm=[0.0, 0.0, 0.0],
            rotation_deg=[90.0, 0.0, 0.0],
            scale=[1.0, 1.0, 1.0],
            attachment_point="setting-gallery",
        )
    ]
    if stone_bearing and parsed.style != "plain":
        setting_offset_z = radius_mm - 9.5
        transforms.append(
            ComponentTransform(
                component_id=approved["setting"],
                position_mm=[0.0, 0.0, round(setting_offset_z, 3)],
                rotation_deg=[0.0, 0.0, 0.0],
                scale=[1.0, 1.0, 1.0],
                parent_id=band_id,
                attachment_point="band-setting-gallery",
            )
        )
        if parsed.style == "tennis":
            arc = math.radians(142)
            girdle_radius = radius_mm + parsed.band_width_mm / 2 + 1.0
            for index in range(parsed.stone_count):
                angle = -arc / 2 + arc * index / max(1, parsed.stone_count - 1)
                spacing_mm = arc * girdle_radius / max(1, parsed.stone_count - 1)
                stone_scale = min(0.94, max(0.42, 0.88 * spacing_mm / parsed.gemstone_size_mm))
                transforms.append(
                    ComponentTransform(
                        component_id=approved["gemstone"],
                        position_mm=[
                            round(girdle_radius * math.sin(angle), 3),
                            0.0,
                            round(girdle_radius * math.cos(angle), 3),
                        ],
                        rotation_deg=[0.0, 0.0, round(math.degrees(angle), 3)],
                        scale=[stone_scale, stone_scale, stone_scale],
                        parent_id=band_id,
                        attachment_point="tennis-upper-arc",
                    )
                )
        elif parsed.style == "aurora":
            layout = [(-0.92, 0.72), (0.0, 1.0), (0.92, 0.72)]
            for index, (position_factor, size_factor) in enumerate(layout):
                x = position_factor * parsed.gemstone_size_mm
                top_curve = math.sqrt(max(0.0, radius_mm ** 2 - x ** 2)) - radius_mm
                surface_height = math.sqrt(max(0.0, radius_mm ** 2 - x ** 2)) + parsed.band_width_mm / 2
                girdle_height = surface_height + 1.0
                transforms.append(
                    ComponentTransform(
                        component_id=approved["gemstone"],
                        position_mm=[round(x, 3), 0.0, round(girdle_height, 3)],
                        rotation_deg=[0.0, 0.0, 0.0],
                        scale=[parsed.gemstone_size_mm * size_factor / 5.3] * 3,
                        parent_id=approved["setting"],
                        attachment_point="gemstone-girdle",
                    )
                )
        else:
            transforms.append(
                ComponentTransform(
                    component_id=approved["gemstone"],
                    position_mm=[0.0, 0.0, round(radius_mm + parsed.band_width_mm / 2 + 1.0, 3)],
                    rotation_deg=[0.0, 0.0, 0.0],
                    scale=[parsed.gemstone_size_mm / 5.3] * 3,
                    parent_id=approved["setting"],
                    attachment_point="gemstone-girdle",
                )
            )

    metal, gem, gems = _appearance_materials(parsed)
    assembly = AssemblyConfiguration(
        ring_size=parsed.ring_size,
        ring_inner_diameter_mm=parsed.ring_inner_diameter_mm,
        bracelet_diameter_mm=parsed.bracelet_diameter_mm,
        band_width_mm=parsed.band_width_mm,
        band_thickness_mm=parsed.band_thickness_mm,
        gemstone_size_mm=parsed.gemstone_size_mm,
        transforms=transforms,
        metal_material=metal,
        gemstone_material=gem,
        gemstone_materials=gems,
    )
    logger.info(
        "Assembly planner complete | request=%s step=3d.assembly_planner.completed transforms=%s kind=%s style=%s",
        request_log_id.get(), len(transforms), parsed.kind, parsed.style,
    )
    return assembly


def _appearance_materials(parsed: CandidateJewelryDesign) -> tuple[MaterialProperties, MaterialProperties | None, list[MaterialProperties]]:
    metal_colors = {
        "gold": [0.92, 0.68, 0.31],
        "silver": [0.88, 0.91, 0.96],
        "rose-gold": [0.91, 0.54, 0.46],
    }
    gemstone_colors = {
        "diamond": [0.88, 0.94, 1.0],
        "sapphire": [0.018, 0.085, 0.48],
        "ruby": [0.48, 0.014, 0.055],
        "emerald": [0.024, 0.38, 0.15],
    }
    gem_types = parsed.stone_gems or ([parsed.gem] if parsed.gem != "none" else [])
    if parsed.gemstone_color_hex:
        hex_color = parsed.gemstone_color_hex.lstrip("#")
        selected_rgb = [
            int(hex_color[offset:offset + 2], 16) / 255 for offset in (0, 2, 4)
        ]
        for gem_type in gem_types:
            gemstone_colors[gem_type] = selected_rgb
    elif parsed.gem == "diamond" and parsed.diamond_color:
        gemstone_colors["diamond"] = {
            "white": [0.88, 0.94, 1.0],
            "pink": [0.85, 0.22, 0.48],
            "blue": [0.06, 0.28, 0.85],
            "yellow": [0.95, 0.70, 0.10],
            "green": [0.08, 0.65, 0.30],
        }[parsed.diamond_color]

    iors = {"diamond": 2.42, "sapphire": 1.76, "ruby": 1.76, "emerald": 1.58}
    metal = MaterialProperties(
        name={"gold": "Yellow gold", "silver": "Silver", "rose-gold": "Rose gold"}[parsed.metal],
        color=metal_colors[parsed.metal],
        metallic=0.86,
        roughness=0.22,
        ior=1.5,
        transmission=0.0,
    )
    # High transmission becomes a pale, nearly opaque-looking stone in the
    # browser's glTF lighting. Keep colored gems saturated and facet-readable.
    transmissions = {"diamond": 0.18, "sapphire": 0.06, "ruby": 0.06, "emerald": 0.05}
    gems = []
    for index, name in enumerate(gem_types):
        color = gemstone_colors[name]
        color_label = parsed.gemstone_color if name == parsed.gem else None
        if parsed.style == "aurora":
            color_label = parsed.stone_colors[index]
            hex_color = parsed.stone_color_hexes[index].lstrip("#")
            color = [int(hex_color[offset:offset + 2], 16) / 255 for offset in (0, 2, 4)]
        gems.append(MaterialProperties(
            name=f"{name.capitalize()} ({color_label})" if color_label else name.capitalize(),
            color=color,
            metallic=0.0,
            roughness=0.075 if name == "diamond" else 0.10,
            ior=iors[name],
            transmission=transmissions[name],
        ))
    return metal, gems[0] if gems else None, gems


def plan_assembly_tool(design: dict[str, Any], components: list[dict[str, Any]]) -> dict[str, Any]:
    return plan_assembly(design, components).model_dump()


def _with_database_gem_color_hexes(design: CandidateJewelryDesign) -> CandidateJewelryDesign:
    if design.style != "aurora":
        return design
    color_hexes = [
        query_stone_color_hex(gem=gem, color=color, cut=design.gemstone_shape)
        for gem, color in zip(design.stone_gems, design.stone_colors)
    ]
    if len(color_hexes) != 3 or any(not color for color in color_hexes):
        raise ValueError("MySQL could not verify all three selected Aurora gem colors and cuts")
    return design.model_copy(update={"stone_color_hexes": color_hexes})


def map_material_and_gem_appearance(design: dict[str, Any]) -> dict[str, Any]:
    logger.info("Material mapper started | request=%s step=3d.material_mapper.started", request_log_id.get())
    parsed = _with_database_gem_color_hexes(CandidateJewelryDesign.model_validate(design))
    metal, gem, gems = _appearance_materials(parsed)
    logger.info(
        "Material mapper complete | request=%s step=3d.material_mapper.completed metal=%s gemstone=%s",
        request_log_id.get(), metal.name, gem.name if gem else "none",
    )
    return {
        "metal_material": metal.model_dump(),
        "gemstone_material": gem.model_dump() if gem else None,
        "gemstone_materials": [item.model_dump() for item in gems],
    }


def _state_to_dict(state: dict[str, Any] | AgentState) -> dict[str, Any]:
    if isinstance(state, AgentState):
        return state.model_dump()
    return dict(state)


def _customer_validation_message(decision, state: dict[str, Any] | None = None) -> str:
    """Translate deterministic statuses into concise customer language without another model call."""
    if decision.approved:
        return "Your design passed the required catalog, availability, compatibility, and price checks."
    messages = []
    for check in decision.check_results:
        name = check.check.value
        if check.status.value == "passed":
            if name == "catalog":
                messages.append("The selected components are listed in the catalog.")
            elif name == "inventory":
                messages.append("The requested component quantities are available.")
            elif name == "price":
                messages.append("The price check passed against the stated budget.")
            elif name == "compatibility":
                messages.append("The configuration is supported by the 3D builder.")
        elif check.status.value == "failed":
            if name == "inventory":
                messages.append("The requested quantity is not available; please reduce it or choose another component.")
            elif name == "catalog":
                messages.append("One or more selected components could not be matched to the catalog.")
            elif name == "price":
                messages.append("The verified price is outside the stated budget.")
            elif name == "compatibility":
                messages.append("The 3D builder does not support this configuration as specified.")
        elif check.status.value == "clarification_required":
            if check.clarification is not None:
                messages.append(check.clarification.question)
        elif check.status.value == "technical_error":
            label = {"catalog": "catalog", "inventory": "availability", "price": "price",
                     "compatibility": "3D compatibility", "adaptation": "component mapping"}.get(name, name)
            messages.append(f"I couldn't complete the {label} check, so that part remains unverified.")
        elif check.status.value == "skipped":
            label = {"catalog": "component details", "inventory": "component quantities",
                     "price": "a complete design and currency", "compatibility": "a render-ready configuration",
                     "adaptation": "an approved component mapping"}.get(name, name)
            messages.append(f"I still need {label} to complete that check.")
    return " ".join(dict.fromkeys(messages)) or "I couldn't complete all required checks, so the design remains unverified."


def _focused_check_message(decision, check_names: set[str]) -> str:
    """Describe the requested check to the customer without exposing decision summaries or IDs."""
    by_name = {item.check.value: item for item in decision.check_results}
    statuses = [by_name[name].status.value for name in check_names if name in by_name]
    if decision.route.value == "technical_error" or "technical_error" in statuses:
        if "inventory" in check_names:
            return "I couldn't complete the availability check, so the requested quantity remains unverified. Please try again later."
        return "I couldn't complete the catalog check, so I can't confirm whether those components are listed right now. Please try again later."
    if decision.route.value == "clarification_required" or "clarification_required" in statuses:
        return _customer_validation_message(decision)
    if "inventory" in check_names:
        catalog = by_name.get("catalog")
        inventory = by_name.get("inventory")
        if inventory is not None and inventory.inventory_components:
            matches = {
                item.selected_component_id: item
                for item in (catalog.catalog_matches if catalog is not None else [])
                if item.selected_component_id is not None
            }
            lines = []
            for item in inventory.inventory_components:
                match = matches.get(item.component_id)
                attributes = match.requested_attributes if match is not None else {}
                descriptor = [
                    str(attributes[key]).strip()
                    for key in ("cut", "color", "gem", "design", "metal")
                    if attributes.get(key) not in (None, "")
                ]
                label = " ".join(dict.fromkeys(descriptor))
                if not label:
                    label = "selected"
                if item.component_type == "stone":
                    label += " stones"
                elif item.component_type == "charm":
                    label += " charms"
                if not item.exists:
                    lines.append(f"I couldn't find {label} in inventory.")
                elif item.requested_quantity is not None and item.available_quantity is not None:
                    if item.quantity_sufficient is False:
                        shortage = item.requested_quantity - item.available_quantity
                        line = (
                            f"I found {item.available_quantity} {label}; you requested "
                            f"{item.requested_quantity}, so {shortage} more would be needed. "
                            "You could choose a smaller quantity or ask me to check another component."
                        )
                    else:
                        line = (
                            f"There are enough {label} for your request: "
                            f"{item.requested_quantity} requested and {item.available_quantity} available."
                        )
                    lines.append(line)
            if lines:
                return " ".join(lines) + " This check covers availability only."
    if "failed" in statuses:
        if "inventory" in check_names:
            return "I couldn't verify the requested quantity from the available inventory evidence. Please try another quantity or component after the check completes."
        return "I couldn't find a catalog match for the confirmed component details. You can revise those details or ask about other options."
    if statuses and all(status == "passed" for status in statuses):
        if "inventory" in check_names:
            return "The requested component quantity is available in inventory. This check covers availability only."
        return "The requested components are listed in the catalog. This check covers catalog listings only."
    return _customer_validation_message(decision)


class ConfigurationAgent:
    """LangGraph wrapper around three real LangChain tools."""

    def __init__(
        self,
        *,
        database_evidence_provider: DatabaseEvidenceProvider | None = None,
        pricing_evidence_provider: PricingEvidenceProvider | None = None,
        three_d_evidence_provider: ThreeDEvidenceProvider | None = None,
    ) -> None:
        self.database_evidence_provider = database_evidence_provider
        self.pricing_evidence_provider = pricing_evidence_provider
        self.three_d_evidence_provider = three_d_evidence_provider
        try:
            from langchain_core.tools import StructuredTool
            self.component_lookup_tool = StructuredTool.from_function(
                func=lookup_components,
                name="component_3d_library_lookup",
                description="Look up approved 3D components from the SheCraft component manifest.",
                args_schema=DesignToolInput,
                handle_tool_error=True,
            )
            self.assembly_planner_tool = StructuredTool.from_function(
                func=plan_assembly_tool,
                name="modular_3d_assembly_planner",
                description="Calculate validated component transforms and an assembly configuration.",
                args_schema=AssemblyPlannerToolInput,
                handle_tool_error=True,
            )
            self.material_mapper_tool = StructuredTool.from_function(
                func=map_material_and_gem_appearance,
                name="material_gem_appearance_mapper",
                description="Map the selected metal and gemstone to PBR appearance properties.",
                args_schema=DesignToolInput,
                handle_tool_error=True,
            )
        except Exception as exc:
            raise RuntimeError(f"LangChain tools are unavailable: {exc}") from exc
        self.provider_error: str | None = None
        self.last_request_error: str | None = None
        self.last_request_succeeded = False
        self.provider: str | None = None
        self.model_name: str | None = None
        self._api_key = os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GOOGLE_API_KEY", "").strip()
        try:
            if self._api_key:
                self.provider = "gemini"
                self.model_name = (os.getenv("GEMINI_MODEL") or os.getenv("REQUIREMENTS_MODEL") or DEFAULT_GEMINI_MODEL).strip()
                from langchain_google_genai import ChatGoogleGenerativeAI
                gemini_config = dict(
                    model=self.model_name,
                    google_api_key=self._api_key,
                    vertexai=False,
                    timeout=30,
                    max_retries=0,
                )
                # Gemini 3.5 Flash Lite enforces fixed sampling defaults and warns
                # whenever temperature is supplied, so omit that unsupported option.
                if not self.model_name.casefold().endswith("gemini-3.5-flash-lite"):
                    gemini_config["temperature"] = 0
                self.model = ChatGoogleGenerativeAI(**gemini_config)
            elif os.getenv("OLLAMA_MODEL", "").strip():
                self.provider = "ollama"
                self.model_name = os.getenv("OLLAMA_MODEL", "").strip()
                from langchain_ollama import ChatOllama
                self.model = ChatOllama(
                    model=self.model_name,
                    base_url=os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434"),
                    temperature=0,
                    client_kwargs={"timeout": 8},
                )
            else:
                self.model = None
        except Exception as exc:
            self.model = None
            self.provider_error_type, self.provider_error = _provider_failure(exc)
            logger.error(
                "Could not initialize configured %s provider model=%s error_type=%s",
                self.provider,
                self.model_name,
                type(exc).__name__,
            )
        # Provider construction is server-owned; absent configuration stays fail-closed.
        if self.three_d_evidence_provider is None:
            try:
                from .evidence import validate_configuration_evidence
                self.three_d_evidence_provider = ThreeDAgentEvidenceProvider(validate_configuration_evidence)
            except Exception as exc:
                logger.error("Validation provider unavailable | agent=three_d error_type=%s", type(exc).__name__)
        if self.database_evidence_provider is None and self.model is not None:
            try:
                database_interface = ValidationDatabaseEvidenceInterface(self.model)
                self.database_evidence_provider = DatabaseAgentEvidenceProvider(
                    catalog_callable=database_interface.catalog_candidates,
                    inventory_callable=database_interface.inventory_snapshot,
                )
            except Exception as exc:
                logger.error("Validation provider unavailable | agent=database error_type=%s", type(exc).__name__)
        if self.pricing_evidence_provider is None:
            preview_endpoint = os.getenv("SHECRAFT_PRICING_PREVIEW_URL", "").strip()
            approved_currency = os.getenv("SHECRAFT_PRICE_CURRENCY", "").strip().upper()
            if preview_endpoint and approved_currency:
                try:
                    self.pricing_evidence_provider = BackendPricingEvidenceProvider(
                        endpoint=preview_endpoint,
                        currency_verifier=lambda value: value.strip().upper() == approved_currency,
                    )
                except Exception as exc:
                    logger.error("Validation provider unavailable | agent=pricing error_type=%s", type(exc).__name__)
        self._graph = build_assistant_graph(
            AgentState,
            input_guard=self._input_guard,
            output_guard=self._output_guard,
            supervisor=self._supervisor,
            jewelry_specialist=self._run_specialist,
            rag_specialist=self._run_rag_specialist,
            database_specialist=self._run_database_specialist,
            requirements_specialist=self._run_requirements_specialist,
            validation=self._validate,
        )

    @property
    def provider_status(self) -> dict[str, Any]:
        configured = self.provider is not None
        return {
            "configured": configured,
            "llm_configured": bool(self.model),
            "provider": self.provider or "none",
            "llm_provider": self.provider or "none",
            "model": self.model_name,
            "initialized": bool(self.model),
            "connection": (
                "failed" if self.provider_error or self.last_request_error
                else "verified" if self.last_request_succeeded
                else "not_tested"
            ),
            "error": self.provider_error or self.last_request_error,
            "error_type": getattr(self, "provider_error_type", None) or getattr(self, "last_request_error_type", None),
            "validation_providers": {
                "database": self.database_evidence_provider is not None,
                "pricing": self.pricing_evidence_provider is not None,
                "three_d": self.three_d_evidence_provider is not None,
            },
        }

    def _input_guard(self, state: AgentState | dict[str, Any]) -> dict[str, Any]:
        values = _state_to_dict(state)
        safe, rejection = inspect_user_message(values.get("question"))
        trace = list(values.get("trace", []))
        trace.append({
            "stage": "guard.input",
            "tool": "input_guard",
            "status": "passed" if safe else "rejected",
        })
        update: dict[str, Any] = {
            "input_safe": safe,
            "guard_message": rejection,
            "trace": trace,
        }
        if not safe:
            update["result"] = InterpretationResult(
                route="clarification",
                clarification=rejection or "Please enter a jewelry question or design request.",
            )
        logger.info(
            "Input guard | request=%s outcome=%s",
            request_log_id.get(), "passed" if safe else "rejected",
        )
        return update

    def _output_guard(self, state: AgentState | dict[str, Any]) -> dict[str, Any]:
        values = _state_to_dict(state)
        result = values.get("result")
        try:
            result = result if isinstance(result, InterpretationResult) else InterpretationResult.model_validate(result)
        except Exception:
            result = InterpretationResult(
                route="clarification",
                clarification="I couldn't safely prepare that response. Please ask a jewelry question or design request.",
            )

        if not values.get("input_safe", False):
            result = InterpretationResult(
                route="clarification",
                clarification=values.get("guard_message") or "I can help with jewelry information, catalog availability, and supported 3D designs.",
            )
        else:
            if result.route == "configuration" and result.design is None:
                result = InterpretationResult(
                    route="clarification",
                    clarification="I couldn't validate that design configuration. Please describe the ring or bracelet you want.",
                )
            answer = sanitize_text(result.answer)
            clarification = sanitize_text(result.clarification, 1000)
            if result.route in {"knowledge", "database", "requirements"} and not answer:
                answer = "I couldn't safely prepare an answer. Please rephrase your question."
            if result.route == "clarification" and not clarification:
                clarification = "Please clarify what jewelry information or supported design you need."
            result = result.model_copy(update={
                "answer": answer,
                "clarification": clarification,
                "sources": sanitize_sources(result.sources),
                "draft": sanitize_data(result.draft),
                "options": [text for option in result.options[:10] if (text := sanitize_text(option, 200))],
                "tool_calls": [],
            })

        trace = sanitize_trace(values.get("trace"))
        trace.append({"stage": "guard.output", "tool": "output_guard", "status": "passed"})
        conversation_history: list[dict[str, str]] = []
        prior_history = values.get("conversation_history", [])
        if isinstance(prior_history, list):
            for item in prior_history[-18:]:
                if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
                    continue
                content = sanitize_text(item.get("content"), 2000)
                if content:
                    conversation_history.append({"role": item["role"], "content": content})
        if values.get("input_safe", False):
            customer_message = sanitize_text(values.get("question"), 1000)
            assistant_message = sanitize_text(
                result.answer or result.clarification or "", 8000,
            )
            if customer_message:
                conversation_history.append({"role": "user", "content": customer_message})
            if assistant_message:
                conversation_history.append({"role": "assistant", "content": assistant_message})
        conversation_history = conversation_history[-20:]
        current_design = values.get("current_design")
        if result.route == "configuration" and result.design is not None:
            current_design = sanitize_data(result.design.model_dump(mode="json"))
        logger.info("Output guard | request=%s outcome=passed", request_log_id.get())
        return {
            "result": result,
            "trace": trace,
            "conversation_history": conversation_history,
            "current_design": current_design,
            "requirements_brief": sanitize_data(values.get("requirements_brief")),
        }

    def _run_requirements_specialist(self, state: AgentState | dict[str, Any]) -> dict[str, Any]:
        values = _state_to_dict(state)
        provider_fallback = bool(values.get("use_local")) and self.model is not None
        response = update_requirements(
            values["question"],
            values.get("requirements_brief"),
            values.get("conversation_history", []),
            None if values.get("use_local") else self.model,
        )
        if provider_fallback and response["answer"].startswith(
            "The requirements assistant needs a configured Gemini or Ollama model."
        ):
            # The local fallback intentionally has no LLM. If the configured provider
            # failed earlier in this request, do not misreport that as missing setup.
            response["answer"] = (
                "I couldn't update the design requirements because the configured AI "
                "service is temporarily unavailable. Your saved design details have "
                "not been changed. Please try again shortly."
            )
        brief = response["brief"]
        trace = list(values.get("trace", []))
        trace.append({
            "stage": "requirements.agent",
            "tool": "customer_requirements_specialist",
            "status": (
                "unavailable"
                if self.model is None
                or provider_fallback and "temporarily unavailable" in response["answer"]
                else "completed"
            ),
            "brief_status": brief.get("status"),
            "preference_count": len(brief.get("preferences", [])),
        })
        result = InterpretationResult(
            route="requirements",
            answer=response["answer"],
            draft=brief,
            options=list(brief.get("options", [])),
        )
        return {"result": result, "requirements_brief": brief, "trace": trace}

    def _supervisor(self, state: AgentState) -> dict[str, Any]:
        trace = list(state.trace)
        logger.info("Agent called | agent=Supervisor")
        if state.result is not None:
            result_route = state.result.route
            handed_off = any(event.get("stage") == "supervisor.requirements_handoff" for event in trace)
            if getattr(state.result, "handoff", None) == "requirements" and not _requirements_ran(state):
                logger.info("Workflow handoff | from=Jewelry Design to=requirements_agent reason=customer_choice_missing")
                trace.append({"stage": "supervisor.requirements_handoff", "tool": "supervisor_decision",
                              "status": "completed", "next": "requirements_agent"})
                return {"next_node": "requirements_agent", "trace": trace}
            if result_route == "requirements" and handed_off:
                # The customer asked for a design; continue it once the brief is complete.
                ready = (state.requirements_brief or {}).get("status") == "ready"
                destination = "jewelry_3d_agent" if ready else "end"
                logger.info("Workflow handoff | from=Requirements to=%s", destination)
                trace.append({"stage": "supervisor.return", "tool": "supervisor_decision",
                              "status": "completed", "next": destination})
                return {"next_node": destination, "trace": trace}
            handoff_decision = None
            if result_route == "requirements" and self.model is not None:
                handoff_decision = decide_route(
                    state.question,
                    state.current_design,
                    state.conversation_history,
                    self.model,
                    state.requirements_brief,
                    specialist_result=state.result.model_dump(mode="json"),
                )
            explicit_validation = bool(re.search(
                r"\b(?:complete\s+)?(?:design\s+)?validation\b|\bvalidate\b|"
                r"\bcheck\s+(?:the\s+)?(?:inventory|compatibility|price|budget)\b",
                state.question,
                re.IGNORECASE,
            ))
            needs_validation = (
                result_route == "configuration"
                or state.focused_inventory_case is not None
                or explicit_validation
            )
            source_agent = {
                "requirements": "Requirements",
                "database": "Database",
                "knowledge": "RAG",
                "configuration": "Jewelry Design",
            }.get(result_route, result_route)
            if handoff_decision is not None and handoff_decision.route == "jewelry_design":
                destination = "jewelry_3d_agent"
            else:
                destination = "validation" if needs_validation else "end"
            logger.info("Workflow handoff | from=%s to=%s", source_agent, destination)
            trace.append({
                "stage": "supervisor.return",
                "tool": "supervisor_decision",
                "status": "completed",
                "next": destination,
            })
            return {"next_node": destination, "trace": trace}

        self._require_model()
        model = self.model
        decision = decide_route(
            state.question,
            state.current_design,
            state.conversation_history,
            model,
            state.requirements_brief,
        )
        interpreted_inventory_case = None
        if decision.focused_inventory_intent is not None:
            interpreted_inventory_case = focused_inventory_case_from_interpretation(
                state.question, decision.focused_inventory_intent, state.requirements_brief,
            )
        result = None
        next_node = "end"
        if decision.route == "jewelry_design":
            next_node = "jewelry_3d_agent"
        elif decision.route == "knowledge":
            next_node = "rag_agent"
        elif decision.route == "database":
            next_node = "database_agent"
        elif decision.route == "requirements":
            next_node = "requirements_agent"
        elif decision.route == "validation":
            next_node = "validation"
        else:
            result = InterpretationResult(
                route=decision.route,
                clarification=decision.clarification if decision.route == "clarification" else None,
            )
        logger.info(
            "Supervisor route | route=%s next=%s",
            decision.route, next_node,
        )
        return {
            "next_node": next_node,
            "focused_inventory_case": interpreted_inventory_case,
            "response_mode": decision.response_mode or "text",
            "trace": [*trace, {
                "stage": "supervisor.route",
                "tool": "supervisor_decision" if model is not None else "local_semantic_routing",
                "status": "completed",
                "route": decision.route,
                "next": next_node,
            }],
            "result": result,
        }

    def _run_specialist(self, state: AgentState | dict[str, Any]) -> dict[str, Any]:
        """Run the configured specialist using the shared ReAct loop."""
        self._require_model()
        values = _state_to_dict(state)
        return self._react(values)

    def _require_model(self) -> None:
        if self.model is None:
            raise LLMUnavailableError(self.provider_error or "No configured LLM: configure Gemini or Ollama in ai-service/.env and restart the assistant.")

    def _run_rag_specialist(self, state: AgentState | dict[str, Any]) -> dict[str, Any]:
        values = _state_to_dict(state)
        if self.model is not None and not values.get("use_local", False):
            response = answer_with_react(
                values["question"],
                values.get("response_mode", "text"),
                request_log_id.get(),
                self.model,
            )
        else:
            response = retrieve_and_answer(
                values["question"],
                values.get("response_mode", "text"),
                request_log_id.get(),
            )
        trace = list(values.get("trace", []))
        trace.append({
            "stage": "rag.agent",
            "tool": "jewelry_rag_service",
            "status": "completed",
            "response_mode": response["response_mode"],
            "source_count": len(response["sources"]),
        })
        result = InterpretationResult(
            route="knowledge",
            answer=response["answer"],
            sources=response["sources"],
            response_mode=response["response_mode"],
        )
        return {"result": result, "trace": trace}

    def _run_database_specialist(self, state: AgentState | dict[str, Any]) -> dict[str, Any]:
        values = _state_to_dict(state)
        conversation_history = values.get("conversation_history", [])
        last_assistant_question = next((
            str(item.get("content", ""))
            for item in reversed(conversation_history)
            if isinstance(item, dict) and item.get("role") == "assistant"
        ), "")
        pending_catalog_match = re.search(
            r"\b(?:what|which)\s+(?P<field>metal|material|style|stone|gem)\b|"
            r"\b(?P<field2>metal|material|style|stone|gem)\s+would\s+you\s+like\b",
            last_assistant_question, re.IGNORECASE,
        )
        pending_field = (pending_catalog_match.group("field") or pending_catalog_match.group("field2")).casefold() if pending_catalog_match else None
        if pending_field == "material":
            pending_field = "metal"
        if pending_field == "gem":
            pending_field = "stone"
        pending_catalog_selection = pending_field in {"metal", "style", "stone"} and len(
            str(values.get("question", "")).split()
        ) <= 5
        database_question = (
            f"Current customer message:\n{values['question']}\n"
            f"Recent conversation for resolving short answers:\n"
            f"{json.dumps(conversation_history[-8:], ensure_ascii=False)}\n"
            f"Current confirmed design brief:\n"
            f"{json.dumps(values.get('requirements_brief'), ensure_ascii=False)}"
        )
        if self.model is None:
            response = {
                "answer": "Live database questions need a configured Gemini or Ollama model. Set it in ai-service/.env and restart the assistant.",
                "tables": [],
                "row_count": 0,
            }
            status = "unavailable"
        else:
            try:
                response = answer_database_question(database_question, self.model)
                status = "completed"
            except Exception as exc:
                logger.error(
                    "Database specialist unavailable | request=%s error_type=%s",
                    request_log_id.get(), type(exc).__name__,
                )
                response = {
                    "answer": "I couldn't complete the live catalog check right now. Please try again shortly.",
                    "tables": [],
                    "row_count": 0,
                }
                status = "unavailable"

        trace = list(values.get("trace", []))
        trace.append({
            "stage": "database.agent",
            "tool": "read_only_mysql_query",
            "status": status,
            "tables": response["tables"],
            "row_count": response["row_count"],
        })
        requirements_brief = values.get("requirements_brief")
        if status == "completed" and pending_catalog_selection:
            selected = next((
                option for option in response.get("options", [])
                if str(option).strip().casefold() == str(values["question"]).strip().casefold()
            ), None)
            if selected is not None:
                requirements_brief = dict(requirements_brief or {})
                preferences = [
                    item for item in requirements_brief.get("preferences", [])
                    if not isinstance(item, dict) or item.get("field") != pending_field
                ]
                preferences.append({"field": pending_field, "value": selected, "intent": "required"})
                requirements_brief["preferences"] = preferences
                requirements_brief["missing"] = [
                    field for field in requirements_brief.get("missing", []) if field != pending_field
                ]
                requirements_brief["pending_options"] = [
                    field for field in requirements_brief.get("pending_options", []) if field != pending_field
                ]
                if requirements_brief.get("option_field") == pending_field:
                    remaining_fields = requirements_brief["pending_options"] or requirements_brief["missing"]
                    requirements_brief["option_field"] = remaining_fields[0] if remaining_fields else None
        source = []
        if response["tables"]:
            source = [{
                "label": "DB1",
                "kind": "database",
                "file_name": "Jewelry database",
                "excerpt": f"Live read-only result from: {', '.join(response['tables'])}.",
            }]
        result = InterpretationResult(
            route="database",
            answer=response["answer"],
            sources=source,
        )
        return {"result": result, "trace": trace, "requirements_brief": requirements_brief}

    def _react(self, state: dict[str, Any]) -> dict[str, Any]:
        logger.info("ReAct agent started | request=%s step=3d.react.started provider=%s", request_log_id.get(), self.provider)
        if self.model is None:
            raise RuntimeError("No configured LLM: set GEMINI_API_KEY or OLLAMA_MODEL")
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from langchain_core.tools import StructuredTool, ToolException

        current = dict(state.get("current_design") or {})
        confirmed_diameter = _ring_diameter_from_brief(
            state.get("requirements_brief"), current.get("kind"),
        )
        if confirmed_diameter is not None:
            current.update(
                kind="ring",
                ring_inner_diameter_mm=confirmed_diameter,
                ring_size=None,
                size=None,
                awaiting_ring_size=False,
            )
        pending_size_reply = current.get("awaiting_ring_size") and is_ring_size_reply(state["question"], current)
        confirmed_size = resolve_ring_size(state["question"], current) if pending_size_reply else None
        if pending_size_reply and confirmed_size is None:
            confirmed_diameter = _ring_diameter_from_reply(state["question"])
            if confirmed_diameter is not None:
                current.update(
                    kind="ring",
                    ring_inner_diameter_mm=confirmed_diameter,
                    ring_size=None,
                    size=None,
                    awaiting_ring_size=False,
                )
            else:
                return {**state, "result": InterpretationResult(
                    route="clarification", draft=current, missing_fields=["ring_size"],
                    clarification=RING_SIZE_QUESTION,
                ), "assembly": None}
        elif confirmed_size is not None:
            current.update(
                kind="ring",
                ring_size=confirmed_size,
                ring_inner_diameter_mm=None,
                awaiting_ring_size=False,
            )

        manifest = load_manifest()
        pending_style_result = _pending_style_clarification(
            state["question"], current, manifest, state.get("conversation_history")
        )
        if pending_style_result is not None:
            return {
                **state,
                "result": pending_style_result,
                "assembly": None,
            }

        def validate_template_input(func):
            @wraps(func)
            def invoke(design: dict[str, Any], **kwargs):
                design = dict(design)
                if current.get("ring_inner_diameter_mm") is not None:
                    design["ring_inner_diameter_mm"] = current["ring_inner_diameter_mm"]
                    design["ring_size"] = None
                elif current.get("ring_size") is not None:
                    design["ring_size"] = current["ring_size"]
                    design["ring_inner_diameter_mm"] = None
                CandidateJewelryDesign.model_validate(design)
                try:
                    return func(design, **kwargs)
                except ValueError as exc:
                    # The existing planner rejects missing approved records.
                    # Return input feedback to ReAct without changing geometry.
                    logger.warning("event=3d.tool_input_rejected request=%s tool=%s error_type=%s", request_log_id.get(), func.__name__, type(exc).__name__)
                    raise ToolException("The supplied component records do not form a valid approved assembly. Obtain a successful component lookup for this design and pass its returned records to the planner, or request clarification.") from exc
            return invoke

        tools = [tool.model_copy(update={"func": validate_template_input(tool.func), "handle_validation_error": True}) if hasattr(tool, "model_copy") else tool for tool in (
            self.component_lookup_tool, self.assembly_planner_tool, self.material_mapper_tool,
        )]

        def consult_database(question: str) -> dict[str, Any]:
            if not full_validation_required(state):
                raise ToolException("Commercial evidence is outside this preview request's scope. Use the approved renderer configuration tools.")
            try:
                response = answer_database_question(question, self.model)
            except RuntimeError as exc:
                if str(exc) != "Database ReAct agent did not query live database records.":
                    raise
                # No catalog evidence was produced. Keep the existing agent's
                # fail-closed contract, but allow ReAct to clarify a misrouted
                # technical question instead of aborting the customer turn.
                raise ToolException("No live database query evidence was produced. Do not make catalog claims from this result. Renderer constraints are supplied in the input schema and cross-field rules; use them for technical clarification and supported alternatives.") from exc
            return SpecialistEvidence.model_validate(response).model_dump()

        rag_unavailable = False

        def consult_rag(question: str) -> dict[str, Any]:
            nonlocal rag_unavailable
            from urllib.error import URLError
            if not rag_unavailable:
                try:
                    return SpecialistEvidence.model_validate(answer_with_react(question, "text", request_log_id.get(), self.model)).model_dump()
                except RuntimeError as exc:
                    if not isinstance(exc.__cause__, (URLError, TimeoutError, OSError)):
                        raise
                    rag_unavailable = True
                    logger.warning("event=3d.rag_unavailable request=%s tool=consult_rag_agent status=unavailable error_type=%s",
                                   request_log_id.get(), type(exc.__cause__).__name__)
            # Tool feedback, not a customer answer or fabricated retrieval result.
            # Remember failure only for this invocation; do not repeatedly hit an
            # unavailable optional service within the same reasoning turn.
            raise ToolException("RAG retrieval is unavailable; no retrieved evidence or citations were obtained. Do not retry retrieval in this turn. Use the supplied renderer schema and cross-field rules for technical clarification. If retrieval is required to answer the customer, submit clarification about the unavailable evidence, without unsupported claims or approval.")

        tools.extend([
            StructuredTool.from_function(func=consult_database, name="consult_database_agent", args_schema=SpecialistQuestion,
                handle_tool_error=True,
                description="Ask the existing Database Agent for live catalog recommendations, prices, gemstone origin, inventory and budget evidence. Include all relevant customer constraints. Not for renderer limits: those are supplied by the input schema and cross-field validator rules."),
            StructuredTool.from_function(func=consult_rag, name="consult_rag_agent", args_schema=SpecialistQuestion,
                handle_tool_error=True,
                description="Ask the existing RAG Agent for jewelry knowledge or supporting evidence absent from the supplied inputs. Not for renderer constraints, counts or configuration errors: use the supplied schema and cross-field rules. It cannot establish live catalog prices or inventory."),
        ])
        if not full_validation_required(state):
            tools = [tool for tool in tools if getattr(tool, "name", None) != "consult_database_agent"]

        size_evidence = f"Confirmed US ring size from this turn: {confirmed_size:g}\n" if confirmed_size is not None else ""
        named_style = next(filter(None, (
            _named_storefront_style(item.get("content", ""), manifest)
            for item in [{"content": state["question"]}, *reversed(state.get("conversation_history") or [])]
            if isinstance(item, dict) and item.get("role", "user") == "user"
        )), None)
        if named_style:
            size_evidence += (f"Storefront style named by the customer: {named_style[0]} "
                              f"(renderer style \"{named_style[1]}\"). Use it; do not ask for the style again.\n")
        evidence_prompt = (
            f"Customer request: {state['question']}\n"
            f"Server requires complete validation: {full_validation_required(state)}\n"
            f"Current design: {json.dumps(state.get('current_design'))}\n"
            f"{size_evidence}"
            f"Saved customer requirements brief: {json.dumps(state.get('requirements_brief'))}\n"
            f"Recent conversation: {json.dumps(state['conversation_history'])}\n"
            f"Available inventory: {json.dumps(state.get('inventory', [])[:200])}\n"
            f"Available materials: {json.dumps(state.get('materials', [])[:100])}\n"
            f"Approved component manifest: {json.dumps(manifest)}"
            f"\nValidated renderer input schema: {json.dumps(CandidateJewelryDesign.model_json_schema())}"
            # Pydantic's JSON schema omits cross-field model validators. Supply
            # the actual validation rules, rather than duplicating their limits.
            f"\nRenderer cross-field validation rules:\n{inspect.getsource(CandidateJewelryDesign.validate_kind)}"
            f"\nActual renderer appearance capabilities:\n{inspect.getsource(_appearance_materials)}"
            f"\nAccepted requirements brief (customer choices; do not invent mappings): {json.dumps(state.get('requirements_brief'))}\n"
            "For a ring, use ring_inner_diameter_mm when the accepted brief supplies an inner diameter in mm; preserve the exact value. Use ring_size only for an explicitly confirmed US size. Never convert between them.\n"
            "Use the standard 60 mm bracelet diameter only for a geometry preview outside complete validation when no diameter was requested.\n"
            "Use the selected gemstone shape and dimensions; renderer bounds are in the validated design schema and component manifest.\n"
            "Use only tools required to satisfy this request. Do not force every tool."
        )
        response = run_react_agent(
            model=self.model,
            tools=tools,
            system_prompt=THREE_D_SYSTEM_PROMPT,
            user_message=HumanMessage(content=evidence_prompt),
            agent_name="jewelry_3d",
            response_format=InterpretationResult,
            max_iterations=4,
        )
        messages = response.get("messages", [])
        trace = list(state["trace"])
        assembly_payload = None
        mapped_materials = None
        catalog_evidence = []
        specialist_evidence = []
        for message in messages:
            if isinstance(message, AIMessage):
                for call in getattr(message, "tool_calls", []) or []:
                    trace.append({
                        "stage": "3d.react_tool_call",
                        "tool": call.get("name"),
                        "status": "invoked",
                    })
            if isinstance(message, ToolMessage):
                tool_name = getattr(message, "name", "") or "langchain_tool"
                try:
                    value = json.loads(message.content) if isinstance(message.content, str) else message.content
                except (json.JSONDecodeError, TypeError):
                    value = message.content
                trace.append({
                    "stage": "3d.react_tool_result",
                    "tool": tool_name,
                    "status": "failed" if message.status == "error" else "completed",
                })
                if isinstance(value, dict):
                    if tool_name in {"consult_database_agent", "consult_rag_agent"} and message.status != "error":
                        evidence = SpecialistEvidence.model_validate(value)
                        specialist_evidence.append(evidence)
                        if tool_name == "consult_database_agent":
                            catalog_evidence.append(evidence)
                    if tool_name == "material_gem_appearance_mapper":
                        mapped_materials = value
                    try:
                        assembly_payload = AssemblyConfiguration.model_validate(value).model_dump()
                    except (ValueError, TypeError):
                        pass

        if assembly_payload and mapped_materials:
            assembly_payload["metal_material"] = mapped_materials["metal_material"]
            assembly_payload["gemstone_material"] = mapped_materials["gemstone_material"]
            assembly_payload["gemstone_materials"] = mapped_materials["gemstone_materials"]
        result = response.get("structured_response")
        if isinstance(result, dict):
            result = InterpretationResult.model_validate(result)
        if not isinstance(result, InterpretationResult):
            result = _parse_final_interpretation(messages)
        result = result.model_copy(update={"handoff": None})  # server-owned
        if result.route == "configuration" and result.design is not None:
            dimension_updates = {}
            if current.get("ring_inner_diameter_mm") is not None:
                dimension_updates.update(
                    kind="ring",
                    ring_inner_diameter_mm=current["ring_inner_diameter_mm"],
                    ring_size=None,
                )
            elif current.get("ring_size") is not None:
                dimension_updates.update(
                    kind="ring",
                    ring_size=current["ring_size"],
                    ring_inner_diameter_mm=None,
                )
            if dimension_updates:
                result = result.model_copy(update={
                    "design": result.design.model_copy(update=dimension_updates),
                })
        if result.route == "configuration" and result.design is not None:
            # When every requirement arrives in one message, the model may fill
            # an unstated metal or gemstone. Ask instead of rendering a guess.
            ungrounded = _ungrounded_design_choices(result.design, state, current)
            if ungrounded:
                logger.warning("event=3d.ungrounded_choice request=%s fields=%s",
                               request_log_id.get(), ",".join(ungrounded))
                draft = result.design.model_dump()
                if "metal" in ungrounded:
                    draft["metal"] = None
                if "gem" in ungrounded:
                    draft.update(gem=None, stone_gems=[], gemstone_color=None,
                                 gemstone_color_hex=None, diamond_color=None)
                result = _requirements_handoff(result, ungrounded, draft)
                assembly_payload = None
        if catalog_evidence and full_validation_required(state):
            # Preserve the observed specialist answer and citations, not an
            # invented price or recommendation reconstructed by the renderer.
            result = result.model_copy(update={
                "answer": "\n\n".join(item.answer for item in catalog_evidence),
            })
        result = result.model_copy(update={"sources": [source for item in specialist_evidence for source in item.sources]})
        if (result.route == "clarification" and result.handoff is None and result.missing_fields
                and _intake_in_progress(state, current)):
            # During intake the Requirements agent asks for every missing customer
            # choice, so one brief and one database-backed options panel stay in sync.
            result = _requirements_handoff(result, list(result.missing_fields), {**current, **(result.draft or {})})
        if result.handoff == "requirements":
            return {**state, "result": result, "trace": trace, "assembly": None}
        if result.route == "configuration" and not full_validation_required(state):
            # Preview status comes from the actual Blender result. Do not
            # concatenate speculative commercial prose from a planning turn.
            result = result.model_copy(update={"answer": None})
        if result.route == "clarification":
            draft = {**current, **(result.draft or {})}
            draft.pop("awaiting_confirmation", None)
            draft.pop("awaiting_ring_size", None)
            draft.pop("pending_3d_field", None)
            next_field = next(iter(result.missing_fields), None)
            if next_field == "ring_size":
                draft.update(kind="ring", ring_size=None, awaiting_ring_size=True)
                result = result.model_copy(update={"clarification": RING_SIZE_QUESTION,
                    "options": []})
            if next_field:
                draft["pending_3d_field"] = next_field
            try:
                valid_current = CandidateJewelryDesign.model_validate(current)
            except ValueError:
                valid_current = None
            if valid_current is not None:
                valid_counts = []
                for count in result.count_options:
                    try:
                        CandidateJewelryDesign.model_validate({**valid_current.model_dump(), "stone_count": count})
                        valid_counts.append(str(count))
                    except ValueError:
                        pass
                if result.count_options:
                    result = result.model_copy(update={"options": list(dict.fromkeys(valid_counts))})
                try:
                    # A missing preference is an unfinished edit. Keep its question
                    # and all accepted edits while checking any actual replacements.
                    CandidateJewelryDesign.model_validate({**draft, **{
                        field: current[field] for field, value in draft.items()
                        if field in current and value is None
                    }})
                except ValueError:
                    draft = {**current, "_pending_design_changes": result.draft or {}}
                    result = result.model_copy(update={"options": list(dict.fromkeys(valid_counts))})
            if draft.get("style") == "tennis" and next_field == "diamond_color" and draft.get(next_field) is None:
                result = result.model_copy(update={"clarification": "What color would you like the diamonds to be?"})
            if draft.get("style") == "tennis" and next_field == "stone_count" and draft.get(next_field) is None:
                result = result.model_copy(update={"clarification": "How many stones would you like around the band? Choose one of the available options shown."})
            if any(option.casefold() == "generate it" for option in result.options):
                try:
                    confirmed = CandidateJewelryDesign.model_validate(draft)
                except ValueError:
                    result = result.model_copy(update={"options": []})
                else:
                    draft["awaiting_confirmation"] = True
                    if confirmed.style == "tennis" and confirmed.ring_size is not None:
                        summary = (f"{confirmed.metal.replace('-', ' ')} tennis ring with "
                                   f"{confirmed.stone_count} {confirmed.diamond_color} diamonds")
                        result = result.model_copy(update={"clarification":
                            f"Your design is a {summary}, US size {confirmed.ring_size:g}. Shall I generate it?"})
                    result = result.model_copy(update={"options": ["Generate it"]})
            if full_validation_required(state, result):
                draft["_requires_full_validation"] = True
            result = result.model_copy(update={"draft": draft})
        assembly = AssemblyConfiguration.model_validate(assembly_payload) if assembly_payload else None
        return {
            **state,
            "result": result,
            "trace": trace,
            "assembly": assembly if result.route == "configuration" else None,
        }

    def _validate(self, state: dict[str, Any]) -> dict[str, Any]:
        state = _state_to_dict(state)
        state["validation_decision"] = None
        logger.info("Validation started | request=%s step=3d.validation.started", request_log_id.get())
        result = (
            InterpretationResult.model_validate(state["result"])
            if isinstance(state.get("result"), dict)
            else state["result"]
        )
        if result is None:
            # The supervisor can send an explicit focused inventory request
            # straight to V2 without first asking a specialist to narrate it.
            result = InterpretationResult(route="database", answer="")
        validation_requested = bool(re.search(
            r"\b(?:complete\s+)?(?:design\s+)?validation\b|\bvalidate\b|"
            r"\bcheck\s+(?:the\s+)?(?:inventory|compatibility|price|budget)\b",
            str(state.get("question", "")), re.IGNORECASE,
        ))
        if result.route == "configuration" and result.design is None:
            # Incomplete requests can still receive the existing Validation
            # Agent's missing-input feedback, but can never reach generation.
            result = result.model_copy(update={"route": "clarification",
                "clarification": "A complete supported design is required before generation."})
            state.update(result=result, assembly=None)
        if result.route == "configuration":
            try:
                if result.design is None:
                    raise ValueError("missing_design")
                selected_color = result.requested_gemstone_color or result.design.gemstone_color
                if result.design.style == "aurora":
                    design = _with_database_gem_color_hexes(result.design)
                    result = result.model_copy(update={"design": design})
                elif selected_color:
                    gem, cut = result.design.gem, result.design.gemstone_shape
                    # A color the model filled in itself is not a customer choice.
                    color_hex = query_stone_color_hex(
                        gem=gem, color=selected_color, cut=cut,
                    ) if _customer_chose_color(selected_color, state) else None
                    if color_hex is None:
                        # The Requirements agent asks for the color with the
                        # in-stock options for this gem and cut from MySQL.
                        logger.info("event=3d.color_handoff request=%s", request_log_id.get())
                        draft = {**result.design.model_dump(), "gemstone_color": None, "gemstone_color_hex": None}
                        return {**state, "assembly": None, "result": _requirements_handoff(
                            result.model_copy(update={"requested_gemstone_color": None}), ["color"], draft)}
                    design = result.design.model_copy(update={
                        "gemstone_color": selected_color.strip(),
                        "gemstone_color_hex": color_hex,
                    })
                    result = result.model_copy(update={"design": design})
                # Rebuild from the final accepted design on every preview turn.
                # The prior assembly may belong to the preceding cut/size choice.
                assembly = plan_assembly(
                    result.design.model_dump(), load_manifest()["components"],
                )
                state["assembly"] = assembly.model_dump()
                check_assembly(result.design, assembly)
            except ValueError as exc:
                logger.warning(
                    "Preview preflight rejected | reason=%s",
                    str(exc) or type(exc).__name__,
                )
                rejected = result.model_copy(update={"route": "clarification", "design": None,
                    "draft": {**(result.design.model_dump() if result.design else result.draft or {}),
                              "_requires_full_validation": full_validation_required(state, result)},
                    "clarification": "The assembly or dimensions do not match a supported configuration. Please correct the design before generating a preview."})
                return {**state, "result": rejected, "assembly": None}
            required = full_validation_required(state)
            result = result.model_copy(update={"validation_mode": "complete" if required else "preview"})
            state["result"] = result
            logger.info("event=3d.validation_scope request=%s scope=%s thread_ref=%s current_design_present=%s brief_present=%s history_count=%s",
                        request_log_id.get(), result.validation_mode, uuid.uuid5(uuid.NAMESPACE_OID, str(state.get("thread_id", ""))).hex[:12],
                        bool(state.get("current_design")), bool(state.get("requirements_brief")), len(state.get("conversation_history", [])))
        if result.route == "configuration" and state.get("trusted_validation_inputs") is not None:
            # Trusted application inputs are sufficient to request validation;
            # the customer need not repeat a particular validation keyword.
            validation = validate_supervisor_state(
                AgentState.model_validate(state), model=self.model,
                database_provider=self.database_evidence_provider,
                pricing_provider=self.pricing_evidence_provider,
                three_d_provider=self.three_d_evidence_provider,
            )
            if validation.decision.approved and validation_binding(state, result.design, assembly, validation.decision) is None:
                return {**state, "result": result.model_copy(update={"route": "clarification", "design": None,
                    "clarification": "Validation evidence does not match the current design."}), "assembly": None}
            return {**state, "result": InterpretationResult.model_validate(validation.result),
                    "validation_decision": validation.decision}
        if result.route == "configuration" and result.validation_mode == "complete":
            # Use the accepted brief and renderer assembly. Unverified catalog
            # IDs, mappings, and prices remain subject to Validation V2.
            case = validation_case(state, result.design, assembly)
            validation = run_validation_agent(
                AgentState.model_validate(state), case, model=self.model,
                database_provider=self.database_evidence_provider,
                pricing_provider=self.pricing_evidence_provider,
                three_d_provider=self.three_d_evidence_provider,
            )
            if validation.decision.approved and validation_binding(state, result.design, assembly, validation.decision) is None:
                return {**state, "result": result.model_copy(update={"route": "clarification", "design": None,
                    "clarification": "Validation evidence does not match the current design."}), "assembly": None}
            if not validation.decision.approved:
                result = result.model_copy(update={
                    "route": "clarification", "clarification": validation.customer_message,
                    "draft": {**(result.draft or {}), **(result.design.model_dump() if result.design else {}),
                              "_requires_full_validation": True},
                    "design": None,
                })
            return {**state, "result": result, "validation_decision": validation.decision,
                    "assembly": assembly if validation.decision.approved else None,
                    "trace": [*state.get("trace", []), {"stage": "validation.complete",
                        "tool": "validation_agent_v2", "status": validation.decision.route.value}]}
        # Explicit inventory questions must use Validation V2's catalog and
        # deterministic inventory checks, even when supervisor fallback routed
        # the turn through the Database or Requirements specialist.
        inventory_case = focused_inventory_case_from_request(
            str(state.get("question", "")), state.get("requirements_brief"),
        )
        if inventory_case is None and state.get("focused_inventory_case") is not None:
            inventory_case = (
                state["focused_inventory_case"]
                if isinstance(state["focused_inventory_case"], ValidationCase)
                else ValidationCase.model_validate(state["focused_inventory_case"])
            )
        if (
            inventory_case is None
            and state.get("next_node") == "validation"
            and re.search(r"\b(?:inventory|stock|availability|in stock)\b", str(state.get("question", "")), re.I)
        ):
            return {
                **state,
                "result": InterpretationResult(
                    route="clarification",
                    clarification="Which catalog component should I check, and what quantity do you need?",
                    missing_fields=["component", "quantity"],
                ),
                "validation_decision": None,
            }
        if inventory_case is not None and inventory_case.inventory_request is not None:
            missing_quantities = [
                component for component in inventory_case.inventory_request.components
                if component.quantity is None
            ]
            if missing_quantities:
                description = " or ".join(
                    " ".join(
                        str(attributes[key]) for key in ("cut", "color", "gem", "design", "metal")
                        if attributes.get(key) not in (None, "")
                    )
                    for item in inventory_case.catalog_requests
                    for attributes in [item.get("requested_attributes", {})]
                ) or "that component"
                return {
                    **state,
                    "result": InterpretationResult(
                        route="clarification",
                        clarification=f"What quantity of {description} would you like me to check?",
                        missing_fields=["quantity"],
                    ),
                    "validation_decision": None,
                }
        if inventory_case is not None:
            if self.model is None or self.database_evidence_provider is None:
                result = InterpretationResult(
                    route="clarification",
                    clarification=(
                        "I couldn't complete the focused inventory validation because the "
                        "Validation Agent or its approved database evidence provider is unavailable."
                    ),
                    missing_fields=["validation_agent", "inventory_evidence"],
                )
                logger.warning(
                    "event=validation_v2.inventory.unavailable request=%s model_available=%s database_provider_available=%s",
                    request_log_id.get(), self.model is not None,
                    self.database_evidence_provider is not None,
                )
                return {**state, "result": result, "validation_decision": None}

            logger.info(
                "event=validation_v2.inventory.started request=%s scope=focused catalog_count=%s requested_quantity=%s",
                request_log_id.get(), len(inventory_case.catalog_requests),
                inventory_case.inventory_request.components[0].quantity,
            )
            validation = run_validation_agent(
                AgentState.model_validate(state), inventory_case, model=self.model,
                database_provider=self.database_evidence_provider,
            )
            if validation.decision.route.value == "technical_error":
                message = (
                    "The focused inventory check could not be completed because an evidence service failed. "
                    "No stock determination was established."
                )
            else:
                message = _focused_check_message(validation.decision, {"catalog", "inventory"})
            result = InterpretationResult(
                route="clarification",
                clarification=message[:1800],
                missing_fields=[
                    check.check.value for check in validation.decision.check_results
                    if check.status.value != "passed"
                ],
            )
            trace = list(state.get("trace", []))
            trace.append({
                "stage": "validation_v2.focused_inventory",
                "tool": "validation_agent_v2",
                "status": validation.decision.route.value,
            })
            logger.info(
                "event=validation_v2.inventory.completed request=%s route=%s approved=%s checks=%s",
                request_log_id.get(), validation.decision.route.value,
                validation.decision.approved,
                ",".join(f"{item.check.value}:{item.status.value}" for item in validation.decision.check_results),
            )
            return {
                **state, "result": result,
                "validation_decision": validation.decision, "trace": trace,
            }
        if result.route in {"requirements", "database"}:
            # For an exact catalog choice confirmed by live DB rows, run the
            # focused Validation Agent handoff. This cannot approve a full design.
            case = focused_catalog_case_from_brief(
                state.get("question", ""), state.get("requirements_brief"),
            )
            preview_only = (
                result.route == "configuration"
                and result.validation_mode == "preview"
                and not validation_requested
                and not full_validation_required(state, result)
            )
            if (
                case is not None and not preview_only
                and self.model is not None and self.database_evidence_provider is not None
            ):
                logger.info(
                    "event=validation_v2.focused.started request=%s scope=catalog request_count=%s",
                    request_log_id.get(), len(case.catalog_requests),
                )
                focused = run_validation_agent(
                    AgentState.model_validate(state), case, model=self.model,
                    database_provider=self.database_evidence_provider,
                )
                focused_summary = _focused_check_message(focused.decision, {"catalog"})
                requirements_brief = state.get("requirements_brief")
                update_fields = {
                    "answer": "\n\n".join(filter(None, [result.answer.strip(), focused_summary])),
                }
                if focused.decision.route.value == "clarification_required":
                    requirements_brief = dict(requirements_brief or {})
                    catalog_check = next((
                        item for item in focused.decision.check_results
                        if item.check.value == "catalog"
                    ), None)
                    clarification = catalog_check.clarification if catalog_check else None
                    option_field = next((
                        field for field in (clarification.affected_fields if clarification else [])
                        if field in {"cut", "color", "weight", "purity", "rarity", "design", "metal"}
                    ), None)
                    options = []
                    if option_field and catalog_check:
                        options = list(dict.fromkeys(
                            str(candidate.attributes[option_field]).strip()
                            for match in catalog_check.catalog_matches
                            if match.status == "ambiguous"
                            for candidate in match.candidates
                            if candidate.attributes.get(option_field) not in (None, "")
                        ))
                    if option_field and len(options) > 1:
                        existing_missing = requirements_brief.get("missing")
                        existing_missing = existing_missing if isinstance(existing_missing, list) else []
                        existing_pending = requirements_brief.get("pending_options")
                        existing_pending = existing_pending if isinstance(existing_pending, list) else []
                        requirements_brief.update({
                            "status": "collecting",
                            "missing": list(dict.fromkeys([
                                *existing_missing, option_field,
                            ])),
                            "pending_options": list(dict.fromkeys([
                                *existing_pending, option_field,
                            ])),
                            "option_field": option_field,
                            "options": options,
                            "next_question": focused_summary,
                        })
                    else:
                        # A rejected selection may have no exact catalog matches.
                        # Do not leave the previous turn's choices visible as if
                        # they were valid for this gem/cut combination.
                        previous_option_field = requirements_brief.get("option_field")
                        missing = requirements_brief.get("missing")
                        pending_options = requirements_brief.get("pending_options")
                        requirements_brief.update({
                            "status": "needs_review",
                            "option_field": None,
                            "options": [],
                            "missing": [
                                field for field in missing
                                if field != previous_option_field
                            ] if isinstance(missing, list) else [],
                            "pending_options": [
                                field for field in pending_options
                                if field != previous_option_field
                            ] if isinstance(pending_options, list) else [],
                            "next_question": focused_summary,
                        })
                    update_fields.update({
                        "answer": focused_summary,
                        "draft": requirements_brief,
                        "options": options,
                    })
                result = result.model_copy(update=update_fields)
                trace = list(state.get("trace", []))
                trace.append({
                    "stage": "validation_v2.focused_catalog",
                    "tool": "validation_agent_v2",
                    "status": focused.decision.route.value,
                })
                logger.info(
                    "event=validation_v2.focused.completed request=%s scope=catalog route=%s approved=%s",
                    request_log_id.get(), focused.decision.route.value, focused.decision.approved,
                )
                return {
                    **state, "result": result,
                    "requirements_brief": requirements_brief,
                    "validation_decision": focused.decision, "trace": trace,
                }
            if not validation_requested:
                return state
        if result.route == "configuration" and result.design is not None and not validation_requested:
            design = result.design
            if state.get("assembly") is not None:
                assembly = AssemblyConfiguration.model_validate(state["assembly"])
                if (
                    assembly.ring_size != design.ring_size
                    or assembly.ring_inner_diameter_mm != design.ring_inner_diameter_mm
                    or assembly.bracelet_diameter_mm != design.bracelet_diameter_mm
                ):
                    raise ValueError("Assembly dimensions must match the validated design")
            if design.gem != "none" and result.validation_mode == "complete":
                quantity = sum(
                    max(0, int(row.get("qty") or 0)) for row in state["inventory"]
                    if str(row.get("gem", "")).casefold() == design.gem
                )
                if quantity < design.stone_count:
                    result = result.model_copy(update={
                        "route": "clarification",
                        "clarification": f"The current inventory has {quantity} {design.gem} stones. Choose a smaller count or a different gemstone.",
                        "missing_fields": ["stone_inventory"],
                    })
                    logger.info("Validation complete | request=%s step=3d.validation.completed outcome=insufficient_inventory", request_log_id.get())
                    return {**state, "result": result, "assembly": None}
        if result.route == "configuration" and result.design is not None and state.get("assembly") is None and not validation_requested:
            result = result.model_copy(update={
                "route": "clarification",
                "clarification": "A compatible 3D assembly could not be planned from the approved components.",
                "missing_fields": ["assembly_configuration"],
            })
            logger.info("Validation complete | request=%s step=3d.validation.completed outcome=missing_assembly", request_log_id.get())
            return {**state, "result": result}

        validation_requested = bool(re.search(
            r"\b(?:complete\s+)?(?:design\s+)?validation\b|\bvalidate\b|"
            r"\bcheck\s+(?:the\s+)?(?:inventory|compatibility|price|budget)\b",
            str(state.get("question", "")), re.IGNORECASE,
        ))
        if (
            validation_requested
            and state.get("trusted_validation_inputs") is None
            and result.route in {"configuration", "clarification", "requirements", "database"}
            and self.model is not None
        ):
            # The brief is server session state. Hand off only accepted direct
            # catalog fields and explicit quantities; unresolved IDs are filled
            # only by the exact catalog evidence dependency in the orchestrator.
            case = complete_case_from_requirements_brief(
                state.get("requirements_brief"), state.get("current_design"),
            )
            if case is not None:
                logger.info(
                    "event=validation_v2.complete.started request=%s scope=complete checks=catalog,inventory,compatibility,adaptation,price",
                    request_log_id.get(),
                )
                validation = run_validation_agent(
                    AgentState.model_validate(state), case, model=self.model,
                    database_provider=self.database_evidence_provider,
                    pricing_provider=self.pricing_evidence_provider,
                    three_d_provider=self.three_d_evidence_provider,
                )
                customer_detail = _customer_validation_message(validation.decision, state)
                result = InterpretationResult(
                    route="clarification",
                    validation_mode="complete",
                    clarification=customer_detail[:1800],
                    missing_fields=[
                        check.check.value for check in validation.decision.check_results
                        if check.status.value != "passed"
                    ],
                )
                logger.info(
                    "event=validation_v2.complete.completed request=%s route=%s approved=%s checks=%s",
                    request_log_id.get(), validation.decision.route.value,
                    validation.decision.approved,
                    ",".join(f"{item.check.value}:{item.status.value}" for item in validation.decision.check_results),
                )
                return {**state, "result": result, "validation_decision": validation.decision}
        logger.info("Validation complete | request=%s step=3d.validation.completed outcome=%s", request_log_id.get(), result.route)
        if result.route != "configuration" or result.design is None or not validation_requested:
            return {**state, "result": result}
        validation = validate_supervisor_state(
            AgentState.model_validate(state),
            model=self.model,
            database_provider=self.database_evidence_provider,
            pricing_provider=self.pricing_evidence_provider,
            three_d_provider=self.three_d_evidence_provider,
        )
        return {
            **state,
            "result": InterpretationResult.model_validate(validation.result),
            "validation_decision": validation.decision,
        }

    def invoke(
        self,
        question: str,
        current_design: dict[str, Any] | None,
        inventory: list[dict[str, Any]],
        materials: list[dict[str, Any]],
        conversation_history: list[dict[str, str]] | None = None,
        thread_id: str | None = None,
        requirements_brief: dict[str, Any] | None = None,
        event_callback=None,
        trusted_validation_inputs: TrustedValidationInputs | None = None,
    ) -> dict[str, Any]:
        thread_id = str(thread_id).strip() if thread_id is not None else ""
        if not thread_id:
            thread_id = str(uuid.uuid4())
        self.last_request_succeeded = False
        self.last_request_error = None
        self.last_request_error_type = None
        config = {"configurable": {"thread_id": thread_id}}
        checkpoint = self._graph.get_state(config)
        snapshot_values = getattr(checkpoint, "values", None)
        checkpoint_values = snapshot_values if isinstance(snapshot_values, dict) else {}
        resumed = bool(checkpoint_values)
        demo("TURN", "==== new customer turn | thread=%s ====", thread_id[:8])
        demo("MESSAGE", "customer -> HumanMessage %s", preview(question))
        if resumed:
            brief = checkpoint_values.get("requirements_brief") or {}
            demo("CHECKPOINT", "loaded thread=%s step=%s -> restored requirements_brief(status=%s, preferences=%s), "
                 "current_design=%s, history=%s msgs", thread_id[:8], (checkpoint.metadata or {}).get("step"),
                 brief.get("status"), len(brief.get("preferences") or []),
                 "yes" if checkpoint_values.get("current_design") else "none",
                 len(checkpoint_values.get("conversation_history") or []))
        else:
            demo("CHECKPOINT", "no checkpoint for thread=%s -> starting new state", thread_id[:8])
        restored_history = conversation_history or []
        if resumed:
            restored_history = checkpoint_values.get("conversation_history", [])
            if not isinstance(restored_history, list):
                restored_history = []
            restored_brief = checkpoint_values.get("requirements_brief")
            logger.info(
                "event=checkpoint.resumed request=%s thread_id=%s history_messages=%s brief_restored=%s",
                request_log_id.get(), thread_id, len(restored_history), restored_brief is not None,
            )
            print_development_trace("checkpoint_restored", {
                "thread_id": thread_id,
                "restored_fields": ["conversation_history", "current_design", "requirements_brief"],
                "history_message_count": len(restored_history),
                "requirements_brief_restored": restored_brief is not None,
                "current_design_restored": checkpoint_values.get("current_design") is not None,
            })
        inputs = {
            "thread_id": thread_id,
            "requirements_brief": checkpoint_values.get("requirements_brief") if resumed else requirements_brief,
            "input_safe": False,
            "guard_message": None,
            "conversation_history": restored_history,
            "question": question,
            "current_design": checkpoint_values.get("current_design") if resumed else current_design,
            "trusted_validation_inputs": trusted_validation_inputs,
            "validation_decision": None,
            "focused_inventory_case": None,
            "inventory": inventory,
            "materials": materials,
            "result": None,
            "assembly": None,
            "trace": [],
            "use_local": False,
            "response_mode": "text",
            "next_node": "end",
        }
        with stream_event_context(event_callback), provider_request_budget():
            try:
                result = self._graph.invoke(inputs, config=config)
                if demo_log_enabled():
                    final = result.get("result")
                    final = final.model_dump() if hasattr(final, "model_dump") else (final or {})
                    design = final.get("design") or {}
                    demo("MESSAGE", "assistant -> customer reply (route=%s) %s", final.get("route"),
                         preview(final.get("answer") or final.get("clarification") or (
                             f"validated {design.get('metal')} {design.get('style')} {design.get('gem')} design"
                             " -> backend renders the 3D preview" if design else "")))
                    saved = self._graph.get_state(config)
                    demo("CHECKPOINT", "saved thread=%s step=%s checkpoint_id=...%s (InMemorySaver)",
                         thread_id[:8], (saved.metadata or {}).get("step"),
                         str((saved.config or {}).get("configurable", {}).get("checkpoint_id", ""))[-8:])
                if self.model is not None and any(
                    event.get("tool") == "supervisor_decision" for event in result.get("trace", [])
                ):
                    self.last_request_succeeded = True
                return result
            except Exception as exc:
                self.last_request_error_type, self.last_request_error = _provider_failure(exc)
                if isinstance(exc, LLMUnavailableError):
                    self.last_request_error = str(exc)
                    self.last_request_error_type = getattr(self, "provider_error_type", None) or "configuration"
                logger.error(
                    "event=request.failed request=%s provider=%s model=%s error_type=%s category=%s http_status=%s",
                    request_log_id.get(), self.provider, self.model_name,
                    type(exc).__name__, self.last_request_error_type, provider_status(exc),
                )
                failure = LLMUnavailableError if provider_status(exc) is not None or isinstance(exc, LLMUnavailableError) else AssistantWorkflowError
                raise failure(self.last_request_error) from exc


class ConfigurationRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    current_design: dict[str, Any] | None = None
    inventory: list[dict[str, Any]] = Field(default_factory=list)
    materials: list[dict[str, Any]] = Field(default_factory=list)
    conversation_history: list[dict[str, str]] = Field(default_factory=list)
    thread_id: str = Field(min_length=1, max_length=128)
    requirements_brief: dict[str, Any] | None = None

    @field_validator("thread_id")
    @classmethod
    def require_non_blank_thread_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("thread_id must not be blank")
        return value


configuration_agent: ConfigurationAgent | None = None


def _get_configuration_agent() -> ConfigurationAgent:
    global configuration_agent
    if configuration_agent is None:
        configuration_agent = ConfigurationAgent()
    return configuration_agent


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    with agent_logging():
        agent = _get_configuration_agent()
        nodes = agent._graph.get_graph().nodes
        logger.info("LangGraph ready | nodes=%s", ",".join(nodes))
        yield


app = FastAPI(title="SheCraft Assistant Agents", version="1.0.0", lifespan=_lifespan)


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", **_get_configuration_agent().provider_status}


def _assistant_payload(result: dict[str, Any]) -> dict[str, Any]:
    interpretation = (
        InterpretationResult.model_validate(result["result"])
        if isinstance(result.get("result"), dict)
        else result["result"]
    )
    payload = interpretation.model_dump()
    if interpretation.design is not None:
        payload["design"] = interpretation.design.model_dump()
    if result.get("assembly") is not None:
        assembly = (
            AssemblyConfiguration.model_validate(result["assembly"])
            if isinstance(result["assembly"], dict)
            else result["assembly"]
        )
        payload["assembly"] = assembly.model_dump()
    payload["trace"] = result.get("trace", [])
    decision = result.get("validation_decision")
    payload["validation"] = decision.model_dump(mode="json") if decision is not None else None
    assembly_value = result.get("assembly")
    bound_assembly = AssemblyConfiguration.model_validate(assembly_value) if assembly_value else None
    payload["validation_binding"] = validation_binding(result, interpretation.design, bound_assembly, decision)
    payload["validation_required"] = full_validation_required(result, interpretation)
    payload["requirements_brief"] = result.get("requirements_brief")
    payload["tool_calls"] = [
        {"name": item["tool"], "stage": item["stage"], "status": item["status"]}
        for item in result.get("trace", [])
    ]
    return payload


@app.post("/v1/assistant/chat/stream")
def run_assistant_stream(
    body: ConfigurationRequest,
    x_request_id: str | None = Header(default=None),
):
    """Stream safe graph/model/tool activity and then the normal assistant result."""
    try:
        request_id = str(uuid.UUID(x_request_id)) if x_request_id else str(uuid.uuid4())
    except ValueError:
        request_id = str(uuid.uuid4())
    events: Queue[dict[str, Any] | None] = Queue()

    def work():
        request_token = request_log_id.set(request_id)
        logger.info("Assistant request started | request=%s step=assistant.started streaming=true", request_id)
        try:
            result = _get_configuration_agent().invoke(
                body.question,
                body.current_design,
                body.inventory,
                body.materials,
                body.conversation_history,
                body.thread_id,
                body.requirements_brief,
                event_callback=lambda event: events.put({"type": "activity", "event": event}),
            )
            payload = _assistant_payload(result)
            logger.info(
                "Assistant request complete | request=%s step=assistant.completed route=%s streaming=true",
                request_id, payload.get("route"),
            )
            events.put({"type": "result", "data": payload})
        except Exception as exc:
            safe_error = str(exc) if isinstance(exc, AssistantWorkflowError) else _provider_failure(exc)[1]
            logger.error(
                "Assistant request failed | request=%s step=assistant.failed reason=%s",
                request_id, type(exc).__name__,
            )
            status_code = (
                503 if "RAG service is unavailable" in safe_error or "RAG service returned HTTP 503" in safe_error
                else 502
            )
            events.put({"type": "error", "message": safe_error, "status_code": status_code})
        finally:
            request_log_id.reset(request_token)
            events.put(None)

    def stream_events():
        Thread(target=work, daemon=True).start()
        while True:
            event = events.get()
            if event is None:
                break
            yield json.dumps({**event, "requestId": request_id}, ensure_ascii=False) + "\n"

    return StreamingResponse(
        stream_events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Request-ID": request_id},
    )


@app.post("/v1/3d/configure", include_in_schema=False)
@app.post("/v1/assistant/chat")
def run_assistant(
    body: ConfigurationRequest,
    x_request_id: str | None = Header(default=None),
) -> dict[str, Any]:
    try:
        request_id = str(uuid.UUID(x_request_id)) if x_request_id else str(uuid.uuid4())
    except ValueError:
        request_id = str(uuid.uuid4())
    request_token = request_log_id.set(request_id)
    logger.info("Assistant request started | request=%s step=assistant.started", request_id)
    try:
        result = _get_configuration_agent().invoke(
            body.question,
            body.current_design,
            body.inventory,
            body.materials,
            body.conversation_history,
            body.thread_id,
            body.requirements_brief,
        )
        payload = _assistant_payload(result)
        interpretation = InterpretationResult.model_validate(payload)
        logger.info("Assistant request complete | request=%s step=assistant.completed route=%s", request_id, interpretation.route)
        return payload
    except Exception as exc:
        safe_error = str(exc) if isinstance(exc, AssistantWorkflowError) else _provider_failure(exc)[1]
        logger.error("Assistant request failed | request=%s step=assistant.failed error_type=%s", request_id, type(exc).__name__)
        status_code = (
            503 if "RAG service is unavailable" in safe_error or "RAG service returned HTTP 503" in safe_error
            else 502
        )
        raise HTTPException(status_code=status_code, detail=safe_error) from exc
    finally:
        request_log_id.reset(request_token)
