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
from pydantic import BaseModel, Field, model_validator

from ..guards.input_guard import inspect_user_message
from ..guards.output_guard import sanitize_data, sanitize_sources, sanitize_text, sanitize_trace
from .logging import agent_logging, logger, request_log_id
from ..db_agent.agent import ValidationDatabaseEvidenceInterface, answer_database_question
from ..rag_agent.agent import answer_with_react, retrieve_and_answer
from ..requirements_agent.agent import update_requirements
from ..shared.logging import invoke_tool_logged, stream_event_context
from ..shared.react import run_react_agent
from ..shared.state import AgentState
from ..shared.provider import provider_request_budget, provider_status
from ..supervisor.graph import build_assistant_graph
from ..supervisor.supervisor import decide_route, nearest_text
from .ring_sizing import RingSize
from .integration_policy import full_validation_required, check_assembly, validation_case, validation_binding
from ..validation.supervisor_adapter import (
    complete_case_from_requirements_brief,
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
from ..validation.schemas import TrustedValidationInputs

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

Tool inputs use a validated design object. Use exact values:
- kind: ring or bracelet
- style: solitaire, tennis, or plain
- metal: gold, silver, or rose-gold
- gem: diamond, sapphire, ruby, emerald, or none
- gemstone_shape: round for the current renderer. Preserve other requested shapes in draft and ask before changing them.
- diamond_color: white, pink, blue, yellow, or green. Catalog display labels must not be passed as renderer identifiers without an approved mapping or an explicit customer choice.
Preserve these canonical values when calling tools; do not substitute display labels.
Never call a tool by keyword matching or a fixed request pattern. Never invent component IDs, asset paths, inventory, dimensions, or PBR values.
Only assembly configurations derived from component-manifest evidence and inventory may proceed to Blender.
For a requested catalog recommendation or budget check, consult the Database Agent before selecting a design. Preserve budget, lab-grown origin and all other customer constraints in draft. Do not claim affordability, availability or a catalog match without its evidence. A renderer preview does not establish a product's price or gemstone origin. If the evidence cannot support the requested recommendation, ask for clarification instead of generating an invented recommendation. Use RAG for relevant knowledge, not live prices or inventory.
Set validation_mode="complete" for a purchase recommendation, a budget-constrained design or a request for full design validation. Use validation_mode="preview" only for a geometry preview or its revisions without purchase/budget approval. The server invokes Validation and withholds generation when complete validation is not approved. Never reduce the requested validation scope to obtain a preview.
An explicitly requested geometry-only preview without a budget or purchase recommendation uses validation_mode="preview". A named catalog style alone does not request purchase validation: use its approved manifest mapping. Count, metal and color revisions of that geometry-only preview retain preview scope. Do not add catalog or purchase validation merely because a style has a storefront name.
After a failed component lookup, correct its design and obtain successful lookup evidence before assembly. Pass the returned approved component records to the planner; do not invent replacements. A recoverable tool error requires corrected inputs or clarification, never a claim of success.
Renderer limits come from the supplied schema and cross-field validator rules, not the catalog. For an unsupported parameter, clarify that technical constraint and suggest valid alternatives using those rules; do not consult the Database Agent to determine renderer limits. Preserve the existing preview and unrelated customer choices while awaiting a supported revision.
For a count-only revision, suggest counts valid for the unchanged current design. Do not offer a different style, metal, color or sizing as a count alternative when the customer requested everything else unchanged.
Return clarification if required fields or compatible components are unavailable.
Preserve unchanged parameters for follow-up modifications.
Preserve storefront style names in draft. Resolve renderer style using catalog_style_mappings in the approved manifest. Aurora Band maps to tennis geometry while retaining Aurora Band as the customer's style. Preserve requested metal, diamond color, ring size and stone count. Never substitute solitaire. Record supplied parameters even when an execution constraint prevents rendering. A subsequent count change edits only that count unless the customer changes another choice.
Use the saved brief and current design to resolve follow-ups and accepted choices. An explicit request to generate is authorization to generate a supported design. Do not ask for another confirmation or ask again for a recorded choice. If a tool rejects an argument, correct its schema representation using the reported field path. Ask the customer only for a genuinely missing choice or consent to a technically different design.
Every ring needs a customer-chosen band metal and a US ring size from 3 to 13 in half-size increments.
Extract customer choices from the request, saved brief, and history. Saved selections apply to revisions of the same design.
Ask for each missing choice in a focused clarification and save the other choices in the draft.
Never default the band metal or color to gold, the style to plain, or the ring size to a preset value.
A plain band requires an explicit plain or no-stone request. Use a style implied by a gemstone only when exactly one approved style supports it.
Wait for the required ring choices before calling ring tools. Collect new choices for a new ring.
For a bracelet, include bracelet_diameter_mm. Use 60.0 unless the customer specifies a supported 50-80 mm diameter.
The current 3D preview supports custom ring size and bracelet inner diameter. For rings, it uses round 5.3 mm gemstones, a 2.0 mm band width, a 2.5 mm band thickness, and four prongs. Other dimensions cannot be rendered by the existing generator. Explain this in customer language without using the word "template". Offer a supported alternative once if needed. After the customer accepts, update the effective dimensions in draft and design, retain unrelated choices, and proceed with their existing generation request. Never ask them to approve the same alternative again. Never claim the preview matches unsupported dimensions.
For tennis designs, collect only missing metal, diamond color, stone count, and ring size or bracelet diameter. Preserve supplied and accepted choices. An existing generation request authorizes generation once these details are available; do not add a confirmation step.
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
    style: Literal["solitaire", "tennis", "plain"]
    metal: Literal["gold", "silver", "rose-gold"]
    gem: Literal["diamond", "sapphire", "ruby", "emerald", "none"]
    gemstone_shape: Literal["round", "oval", "princess", "pear"] = "round"
    gemstone_size_mm: float = Field(default=5.3, ge=4.0, le=12.0)
    band_width_mm: float = Field(default=2.0, ge=1.5, le=8.0)
    band_thickness_mm: float = Field(default=2.5, ge=1.0, le=3.5)
    prong_count: int = Field(default=4, ge=4, le=6)
    stone_count: int = Field(default=1, ge=1, le=32)
    diamond_color: Literal["white", "pink", "blue", "yellow", "green"] | None = None
    ring_size: RingSize | None = None
    bracelet_diameter_mm: float | None = Field(default=None, ge=50.0, le=80.0)

    @model_validator(mode="after")
    def validate_kind(self) -> "CandidateJewelryDesign":
        if self.prong_count not in {4, 6}:
            raise ValueError("prong_count must be 4 or 6")
        if self.kind == "ring" and self.ring_size is None:
            raise ValueError("ring_size is required for a ring")
        if self.kind == "bracelet" and self.bracelet_diameter_mm is None:
            raise ValueError("bracelet_diameter_mm is required for a bracelet")
        if self.style == "plain" and self.gem != "none":
            raise ValueError("plain jewelry cannot include a gemstone")
        if self.gem == "diamond" and self.diamond_color is None:
            raise ValueError("A diamond color must be explicitly selected")
        if self.style == "tennis" and (self.gem != "diamond" or not 8 <= self.stone_count <= 32):
            raise ValueError("tennis style requires diamond inventory and 8-32 stones")
        if self.style != "tennis" and self.stone_count != 1:
            raise ValueError("a non-tennis design supports one gemstone")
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
    bracelet_diameter_mm: float | None = None
    band_width_mm: float
    band_thickness_mm: float
    gemstone_size_mm: float
    transforms: list[ComponentTransform]
    metal_material: MaterialProperties
    gemstone_material: MaterialProperties | None = None


class InterpretationResult(BaseModel):
    route: Literal["knowledge", "database", "requirements", "configuration", "clarification"]
    validation_mode: Literal["preview", "complete"] = "preview"
    answer: str | None = None
    sources: list[dict[str, Any]] = Field(default_factory=list)
    response_mode: Literal["text", "image", "both"] | None = None
    design: CandidateJewelryDesign | None = None
    draft: dict[str, Any] | None = None
    options: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    clarification: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)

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
    """Return fields the current Blender template cannot represent."""
    unsupported = []
    if design.gemstone_shape != "round": unsupported.append("gemstone_shape")
    if design.gemstone_size_mm != 5.3: unsupported.append("gemstone_size_mm")
    if design.band_width_mm != 2.0: unsupported.append("band_width_mm")
    if design.band_thickness_mm != 2.5: unsupported.append("band_thickness_mm")
    if design.prong_count != 4: unsupported.append("prong_count")
    return unsupported


def load_manifest() -> dict[str, Any]:
    if not MANIFEST_PATH.is_file():
        raise RuntimeError(f"Approved component manifest is missing: {MANIFEST_PATH}")
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _compatible_components(design: CandidateJewelryDesign) -> list[dict[str, Any]]:
    return [
        component for component in load_manifest()["components"]
        if design.kind in component["supported_kinds"]
        and design.style in component["supported_styles"]
        and (design.gem if component["role"] == "gemstone" else design.metal) in component["supported_materials"]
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
    required_roles = {"band"} if parsed.style == "plain" else {"band", "setting", "gemstone"}
    if missing := required_roles - approved.keys():
        raise ValueError(f"Missing approved components for: {', '.join(sorted(missing))}")
    if parsed.kind == "ring":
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
    if parsed.style != "plain":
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
            for index in range(parsed.stone_count):
                angle = math.tau * index / parsed.stone_count
                transforms.append(
                    ComponentTransform(
                        component_id=approved["gemstone"],
                        position_mm=[
                            round((radius_mm + 0.55) * math.cos(angle), 3),
                            round((radius_mm + 0.55) * math.sin(angle), 3),
                            11.8,
                        ],
                        rotation_deg=[0.0, 0.0, round(math.degrees(angle), 3)],
                        scale=[0.48, 0.48, 0.48],
                        parent_id=band_id,
                        attachment_point="tennis-upper-arc",
                    )
                )
        else:
            transforms.append(
                ComponentTransform(
                    component_id=approved["gemstone"],
                    position_mm=[0.0, 0.0, round(setting_offset_z + 12.56, 3)],
                    rotation_deg=[0.0, 0.0, 0.0],
                    scale=[parsed.gemstone_size_mm / 5.3, parsed.gemstone_size_mm / 5.3, parsed.gemstone_size_mm / 5.3],
                    parent_id=approved["setting"],
                    attachment_point="gemstone-girdle",
                )
            )

    metal, gem = _appearance_materials(parsed)
    assembly = AssemblyConfiguration(
        ring_size=parsed.ring_size,
        bracelet_diameter_mm=parsed.bracelet_diameter_mm,
        band_width_mm=parsed.band_width_mm,
        band_thickness_mm=parsed.band_thickness_mm,
        gemstone_size_mm=parsed.gemstone_size_mm,
        transforms=transforms,
        metal_material=metal,
        gemstone_material=gem,
    )
    logger.info(
        "Assembly planner complete | request=%s step=3d.assembly_planner.completed transforms=%s kind=%s style=%s",
        request_log_id.get(), len(transforms), parsed.kind, parsed.style,
    )
    return assembly


def _appearance_materials(parsed: CandidateJewelryDesign) -> tuple[MaterialProperties, MaterialProperties | None]:
    metal_colors = {
        "gold": [0.83, 0.53, 0.19],
        "silver": [0.77, 0.80, 0.85],
        "rose-gold": [0.83, 0.42, 0.34],
    }
    gemstone_colors = {
        "diamond": [0.88, 0.94, 1.0],
        "sapphire": [0.018, 0.085, 0.48],
        "ruby": [0.48, 0.014, 0.055],
        "emerald": [0.024, 0.38, 0.15],
    }
    if parsed.gem == "diamond":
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
        metallic=1.0,
        roughness=0.22,
        ior=1.5,
        transmission=0.0,
    )
    gem = None
    if parsed.gem != "none":
        gem = MaterialProperties(
            name=parsed.gem.capitalize(),
            color=gemstone_colors[parsed.gem],
            metallic=0.0,
            roughness=0.14,
            ior=iors[parsed.gem],
            transmission=0.25,
        )
    return metal, gem


def plan_assembly_tool(design: dict[str, Any], components: list[dict[str, Any]]) -> dict[str, Any]:
    return plan_assembly(design, components).model_dump()


def map_material_and_gem_appearance(design: dict[str, Any]) -> dict[str, Any]:
    logger.info("Material mapper started | request=%s step=3d.material_mapper.started", request_log_id.get())
    metal, gem = _appearance_materials(CandidateJewelryDesign.model_validate(design))
    logger.info(
        "Material mapper complete | request=%s step=3d.material_mapper.completed metal=%s gemstone=%s",
        request_log_id.get(), metal.name, gem.name if gem else "none",
    )
    return {
        "metal_material": metal.model_dump(),
        "gemstone_material": gem.model_dump() if gem else None,
    }


def _state_to_dict(state: dict[str, Any] | AgentState) -> dict[str, Any]:
    if isinstance(state, AgentState):
        return state.model_dump()
    return dict(state)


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
                self.model = ChatGoogleGenerativeAI(
                    model=self.model_name,
                    google_api_key=self._api_key,
                    vertexai=False,
                    temperature=0,
                    timeout=30,
                    max_retries=0,
                )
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
        logger.info("Output guard | request=%s outcome=passed", request_log_id.get())
        return {
            "result": result,
            "trace": trace,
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
        if state.result is not None:
            trace.append({
                "stage": "supervisor.return",
                "tool": "supervisor_decision",
                "status": "completed",
                "next": "validation",
            })
            return {"next_node": "validation", "trace": trace}

        self._require_model()
        model = self.model
        provider = self.provider if model is not None else "local"
        logger.info("Supervisor started | request=%s provider=%s", request_log_id.get(), provider)
        decision = decide_route(
            state.question,
            state.current_design,
            state.conversation_history,
            model,
            state.requirements_brief,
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
        else:
            result = InterpretationResult(
                route=decision.route,
                clarification=decision.clarification if decision.route == "clarification" else None,
            )
        logger.info(
            "Supervisor route | request=%s step=supervisor.routed route=%s next=%s provider=%s",
            request_log_id.get(), decision.route, next_node, provider,
        )
        return {
            "next_node": next_node,
            "response_mode": decision.response_mode,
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
        if self.model is None:
            response = {
                "answer": "Live database questions need a configured Gemini or Ollama model. Set it in ai-service/.env and restart the assistant.",
                "tables": [],
                "row_count": 0,
            }
            status = "unavailable"
        else:
            try:
                response = answer_database_question(values["question"], self.model)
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
        return {"result": result, "trace": trace}

    def _local_fallback(self, state: dict[str, Any]) -> dict[str, Any]:
        state = _state_to_dict(state)
        brief = state.get("requirements_brief")
        unresolved = []
        preferences = brief.get("preferences", []) if isinstance(brief, dict) else []
        if preferences:
            style_values = set(CandidateJewelryDesign.model_fields["style"].annotation.__args__)
            metal_values = set(CandidateJewelryDesign.model_fields["metal"].annotation.__args__)
            jewelry_type = next((
                preference.get("value", "").casefold()
                for preference in preferences
                if isinstance(preference, dict) and preference.get("field") == "jewelry_type"
                and isinstance(preference.get("value"), str)
            ), "")
            for preference in preferences:
                if not isinstance(preference, dict) or preference.get("intent") not in {"required", "preferred"}:
                    continue
                field, value = preference.get("field"), preference.get("value")
                if field == "style" and isinstance(value, str) and value.casefold() not in style_values:
                    unresolved.append("approved_style_mapping")
                if field == "metal" and isinstance(value, str) and value.casefold() not in metal_values:
                    unresolved.append("approved_metal_grade_mapping")
                if (
                    field == "measurement" and isinstance(value, str)
                    and jewelry_type == "ring" and "mm" in value.casefold()
                ):
                    unresolved.append("confirmed_us_ring_size_or_approved_diameter_mapping")
        else:
            # A fresh turn may carry these explicit preferences before a Brief
            # exists. The local fallback still cannot translate them into 3D
            # enums or physical dimensions without an approved mapping.
            question = str(state.get("question", ""))
            if re.search(r"\b\d{1,2}\s*k(?:arat)?\s+gold\b", question, re.IGNORECASE):
                unresolved.append("approved_metal_grade_mapping")
            if re.search(r"\b[A-Z][A-Za-z0-9-]*\s+(?:Solitaire|Tennis|Plain)\b", question):
                unresolved.append("approved_style_mapping")
            if (
                re.search(r"\b\d+(?:\.\d+)?\s*mm\b", question, re.IGNORECASE)
                and re.search(r"\bring\b", question, re.IGNORECASE)
                and re.search(r"\b(?:inner\s+)?diameter\b", question, re.IGNORECASE)
            ):
                unresolved.append("confirmed_us_ring_size_or_approved_diameter_mapping")
        unresolved = sorted(set(unresolved))
        if unresolved:
            message = (
                "I couldn't safely map the saved design brief into a 3D configuration. "
                "No preview was generated. Please resolve the unsupported mappings before continuing: "
                + ", ".join(unresolved) + "."
            )
            return {
                **state,
                "result": InterpretationResult(
                    route="clarification",
                    clarification=message,
                    missing_fields=unresolved,
                ),
                "assembly": None,
            }
        logger.info(
            "Local evidence loaded | request=%s step=3d.local_evidence.started stones=%s materials=%s",
            request_log_id.get(), len(state["inventory"]), len(state["materials"]),
        )
        question = str(state["question"])
        inventory = state.get("inventory", [])
        materials = state.get("materials", [])
        manifest = load_manifest()
        trace = list(state["trace"])

        kind_labels = ["ring", "bracelet"]
        kind, kind_score = nearest_text(question, kind_labels)
        current = dict(state.get("current_design") or {})
        if kind_score == 0:
            kind = current.get("kind")
        if kind is None:
            kind = "ring"

        supported_styles = sorted({
            style
            for component in manifest["components"]
            if component["role"] == "band" and kind in component["supported_kinds"]
            for style in component["supported_styles"]
        })
        style_labels = {
            "solitaire": "solitaire single center gemstone",
            "tennis": "tennis eternity",
            "plain": "plain without unadorned",
        }
        style_candidates = [style_labels.get(style, style) for style in supported_styles]
        style_label, style_score = nearest_text(question, style_candidates)
        style = supported_styles[style_candidates.index(style_label)] if style_label in style_candidates else current.get("style", "solitaire")
        if style_score == 0:
            style = current.get("style", "solitaire")

        supported_gems = {
            material for component in manifest["components"] if component["role"] == "gemstone"
            for material in component["supported_materials"]
        }
        available_gems = {
            str(row["gem"]).casefold()
            for row in inventory
            if int(row.get("qty", 0) or 0) > 0
            and str(row.get("gem", "")).casefold() in supported_gems
        }
        gem_label, gem_score = nearest_text(question, sorted(supported_gems))
        gem = current.get("gem")
        if gem_score > 0:
            if gem_label not in available_gems:
                return {
                    **state, "result": InterpretationResult(
                        route="clarification",
                        clarification=f"{gem_label.capitalize()} is unavailable in the current inventory.",
                        missing_fields=["available_gemstone"],
                    ),
                }
            gem = gem_label
        gem = gem or "none"
        if style == "tennis":
            if "diamond" not in available_gems:
                return {
                    **state, "result": InterpretationResult(
                        route="clarification", clarification="A tennis preview requires available diamond inventory.",
                    ),
                }
            gem = "diamond"
        if style == "plain":
            gem = "none"
        elif style == "solitaire" and gem == "none":
            style = "plain"

        metal_labels = [
            " ".join(str(row.get(field, "")) for field in ("metal", "materialID"))
            for row in materials
            if row.get("metal")
        ]
        metal_label, metal_score = nearest_text(question, metal_labels)
        metal_text = metal_label or ""
        metal = current.get("metal")
        if metal_score > 0:
            if "rose" in metal_text.casefold():
                metal = "rose-gold"
            elif "silver" in metal_text.casefold():
                metal = "silver"
            elif "gold" in metal_text.casefold():
                metal = "gold"
        selected_metal = metal
        metal = metal or "gold"

        size_match = re.search(r"\bus\s*(?:ring\s*)?size\s*(\d+(?:\.\d+)?)", question, re.I)
        ring_size = float(size_match.group(1)) if size_match else current.get("ring_size")
        diameter_match = re.search(r"(?:diameter|inner diameter)[^\d]*(\d+(?:\.\d+)?)\s*mm", question, re.I)
        diameter_match = diameter_match or re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*mm\s*", question, re.I)
        bracelet_diameter = float(diameter_match.group(1)) if diameter_match else current.get("bracelet_diameter_mm")

        count_match = re.search(r"(\d+)\s*(?:stones|diamonds|gems)", question, re.I)
        stone_count = int(count_match.group(1)) if count_match else current.get("stone_count")
        if style == "tennis" and not count_match and re.search(r"\bmore\s+(?:stones|diamonds|gems)\b", question, re.I):
            stone_count = None
        color_match = re.search(r"(?<!rose )\b(white|pink|blue|yellow|green)\b(?!\s+gold)", question, re.I)
        color = color_match.group(1).lower() if color_match else current.get("diamond_color")
        if style == "tennis" and not color_match and re.search(r"\b(?:change|different)\b.*\bcolou?r\b", question, re.I):
            color = None

        shape = current.get("gemstone_shape", "round")
        cut_labels = sorted({
            str(row.get("cut"))
            for row in inventory
            if row.get("cut") and str(row["cut"]).casefold() in {"round", "oval", "princess", "pear"}
        })
        cut_label, cut_score = nearest_text(question, cut_labels)
        if cut_label and cut_score >= 0.10:
            shape = cut_label.casefold()

        gem_size_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:mm|millimeter|millimetre)", question, re.I)
        gemstone_size = float(gem_size_match.group(1)) if gem_size_match and not diameter_match else current.get("gemstone_size_mm", 5.3)

        design = {
            "kind": kind,
            "style": style,
            "metal": metal,
            "gem": gem,
            "gemstone_shape": shape,
            "gemstone_size_mm": gemstone_size,
            "band_width_mm": current.get("band_width_mm", 2.0),
            "band_thickness_mm": current.get("band_thickness_mm", 2.5),
            "prong_count": current.get("prong_count", 4),
            "stone_count": stone_count if style == "tennis" else 1,
            "diamond_color": color or "white",
            "ring_size": (ring_size or 7.0) if kind == "ring" else None,
            "bracelet_diameter_mm": (bracelet_diameter or 60.0) if kind == "bracelet" else None,
        }

        if style == "tennis":
            review = _review_tennis_design(question, design, current, {
                "metal": selected_metal, "stone_count": stone_count, "diamond_color": color,
                "ring_size": ring_size, "bracelet_diameter_mm": bracelet_diameter,
            })
            if review is not None:
                logger.info(
                    "Design clarification | request=%s step=3d.clarification fields=%s",
                    request_log_id.get(), review.missing_fields or ["confirmation"],
                )
                return {**state, "result": review}

        trace.append({
            "stage": "3d.local_evidence",
            "tool": "live_inventory_semantic_match",
            "status": "completed",
            "kind": kind,
            "metal": metal,
            "gem": gem,
            "shape": shape,
        })
        try:
            components = invoke_tool_logged(
                self.component_lookup_tool, {"design": design}, agent="jewelry_3d_local",
            )
            trace.append({"stage": "3d.component_lookup", "tool": self.component_lookup_tool.name, "status": "completed", "component_count": len(components)})
        except Exception as exc:
            return {
                **state,
                "trace": trace,
                "result": InterpretationResult(
                    route="clarification",
                    clarification=str(exc),
                    missing_fields=["compatible_component"],
                ),
            }
        try:
            assembly = invoke_tool_logged(
                self.assembly_planner_tool,
                {"design": design, "components": components},
                agent="jewelry_3d_local",
            )
            trace.append({"stage": "3d.assembly_planner", "tool": "modular_assembly_planner", "status": "completed"})
        except Exception as exc:
            return {
                **state,
                "trace": trace,
                "result": InterpretationResult(
                    route="clarification",
                    clarification=str(exc),
                    missing_fields=["assembly_configuration"],
                ),
            }
        mapped = invoke_tool_logged(
            self.material_mapper_tool, {"design": design}, agent="jewelry_3d_local",
        )
        assembly_payload = assembly.model_dump() if hasattr(assembly, "model_dump") else dict(assembly)
        assembly_payload["metal_material"] = mapped["metal_material"]
        assembly_payload["gemstone_material"] = mapped["gemstone_material"]
        assembly = AssemblyConfiguration.model_validate(assembly_payload)
        trace.append({"stage": "3d.material_mapper", "tool": "material_gem_appearance_mapper", "status": "completed"})

        result = InterpretationResult(route="configuration", design=CandidateJewelryDesign.model_validate(design))
        return {**state, "trace": trace, "result": result, "assembly": assembly}

    def _react(self, state: dict[str, Any]) -> dict[str, Any]:
        logger.info("ReAct agent started | request=%s step=3d.react.started provider=%s", request_log_id.get(), self.provider)
        if self.model is None:
            raise RuntimeError("No configured LLM: set GEMINI_API_KEY or OLLAMA_MODEL")
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from langchain_core.tools import StructuredTool, ToolException

        manifest = load_manifest()

        def validate_template_input(func):
            @wraps(func)
            def invoke(design: dict[str, Any], **kwargs):
                parsed = CandidateJewelryDesign.model_validate(design)
                if (parsed.gemstone_shape != "round" or parsed.gemstone_size_mm != 5.3
                        or parsed.band_width_mm != 2.0 or parsed.band_thickness_mm != 2.5
                        or parsed.prong_count != 4):
                    raise ToolException("This preview supports round 5.3 mm stones, 2 mm band width, 2.5 mm band thickness, and four prongs. Preserve any already accepted alternative from the conversation; ask only if the customer has not yet accepted it.")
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

        def consult_rag(question: str) -> dict[str, Any]:
            return SpecialistEvidence.model_validate(answer_with_react(question, "text", request_log_id.get(), self.model)).model_dump()

        tools.extend([
            StructuredTool.from_function(func=consult_database, name="consult_database_agent", args_schema=SpecialistQuestion,
                handle_tool_error=True,
                description="Ask the existing Database Agent for live catalog recommendations, prices, gemstone origin, inventory and budget evidence. Include all relevant customer constraints. Not for renderer limits: those are supplied by the input schema and cross-field validator rules."),
            StructuredTool.from_function(func=consult_rag, name="consult_rag_agent", args_schema=SpecialistQuestion,
                description="Ask the existing RAG Agent for jewelry knowledge or style guidance. It cannot establish live catalog prices or inventory."),
        ])

        evidence_prompt = (
            f"Customer request: {state['question']}\n"
            f"Server requires complete validation: {full_validation_required(state)}\n"
            f"Current design: {json.dumps(state.get('current_design'))}\n"
            f"Saved customer requirements brief: {json.dumps(state.get('requirements_brief'))}\n"
            f"Recent conversation: {json.dumps(state['conversation_history'])}\n"
            f"Available inventory: {json.dumps(state.get('inventory', [])[:200])}\n"
            f"Available materials: {json.dumps(state.get('materials', [])[:100])}\n"
            f"Approved component manifest: {json.dumps(manifest)}"
            f"\nValidated renderer input schema: {json.dumps(CandidateJewelryDesign.model_json_schema())}"
            # Pydantic's JSON schema omits cross-field model validators. Supply
            # the actual validation rules, rather than duplicating their limits.
            f"\nRenderer cross-field validation rules:\n{inspect.getsource(CandidateJewelryDesign.validate_kind)}"
            f"\nAccepted requirements brief (customer choices; do not invent mappings): {json.dumps(state.get('requirements_brief'))}\n"
            "For a ring, include ring_size only when a supported US size from 3-13 is confirmed. A physical inner diameter in millimeters is not a US ring size; ask for an approved conversion or a US size instead of converting it.\n"
            "For a bracelet, include bracelet_diameter_mm only when a supported 50-80 mm diameter is confirmed.\n"
            "The supported 3D template uses round 5.3 mm gemstones, 2.0 mm band width, 2.5 mm band thickness, and four prongs.\n"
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
        result = response.get("structured_response")
        if isinstance(result, dict):
            result = InterpretationResult.model_validate(result)
        if not isinstance(result, InterpretationResult):
            result = _parse_final_interpretation(messages)
        if catalog_evidence:
            # Preserve the observed specialist answer and citations, not an
            # invented price or recommendation reconstructed by the renderer.
            result = result.model_copy(update={
                "answer": "\n\n".join(item.answer for item in catalog_evidence),
            })
        result = result.model_copy(update={"sources": [source for item in specialist_evidence for source in item.sources]})
        if result.route == "clarification":
            draft = {**(state.get("current_design") or {}), **(result.draft or {})}
            draft.pop("awaiting_confirmation", None)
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
                assembly = AssemblyConfiguration.model_validate(state["assembly"]) if state.get("assembly") else None
                check_assembly(result.design, assembly)
            except ValueError as exc:
                logger.warning("event=3d.preflight_rejected request=%s error_type=%s", request_log_id.get(), type(exc).__name__)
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
            # No trusted catalog/pricing inputs exist. Submit only real 3D tool
            # evidence; Validation must report the missing checks, not approve
            # a purchase using a catalog narrative or inferred IDs/currency.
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
            catalog_matches = []
            inventory_details = []
            for check in validation.decision.check_results:
                if check.check.value == "catalog":
                    catalog_matches.extend(
                        f"{item.component_type} catalog: {item.status}"
                        + (f" (ID {item.selected_component_id})" if item.selected_component_id else "")
                        for item in check.catalog_matches
                    )
                elif check.check.value == "inventory":
                    inventory_details.extend(
                        f"{item.component_type} {item.component_id}: requested {item.requested_quantity}, "
                        f"available {item.available_quantity}"
                        for item in check.inventory_components
                    )
            if validation.decision.route.value == "technical_error":
                message = (
                    "The focused inventory check could not be completed because an evidence service failed. "
                    "No stock determination was established."
                )
            else:
                message = validation.customer_message
                details = [*catalog_matches, *inventory_details]
                if details:
                    message = " ".join([message, *details])
                message += " This is a focused inventory check; it does not approve the complete design."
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
        if result.route == "requirements":
            # Requirements has no catalog IDs or quantities. For preferences
            # repeated explicitly in this turn, run a focused V2 catalog check.
            # This scope cannot check stock or price, or approve a full design.
            case = focused_catalog_case_from_brief(
                state.get("question", ""), state.get("requirements_brief"),
            )
            if case is not None and self.model is not None and self.database_evidence_provider is not None:
                logger.info(
                    "event=validation_v2.focused.started request=%s scope=catalog request_count=%s",
                    request_log_id.get(), len(case.catalog_requests),
                )
                focused = run_validation_agent(
                    AgentState.model_validate(state), case, model=self.model,
                    database_provider=self.database_evidence_provider,
                )
                check_details = []
                for check in focused.decision.check_results:
                    if check.check.value != "catalog":
                        continue
                    for match in check.catalog_matches:
                        if match.status == "matched":
                            check_details.append(
                                f"{match.component_type.capitalize()} catalog match: {match.selected_component_id}."
                            )
                        elif match.status == "ambiguous":
                            check_details.append(
                                f"{match.component_type.capitalize()} catalog match is ambiguous; please choose from the returned candidates."
                            )
                        elif match.status == "not_found":
                            check_details.append(
                                f"No exact {match.component_type} catalog match was found for the confirmed attributes."
                            )
                if focused.decision.route.value == "technical_error":
                    focused_summary = (
                        "The focused catalog check could not be completed because an evidence service failed; "
                        "no catalog determination was established."
                    )
                elif any(check.check.value == "catalog" and check.status.value == "failed"
                         for check in focused.decision.check_results):
                    focused_summary = (
                        "The confirmed catalog attributes did not produce an exact match; "
                        "no alternative was selected."
                    )
                else:
                    focused_summary = focused.customer_message
                result = result.model_copy(update={
                    "answer": " ".join(filter(None, [
                        result.answer, focused_summary, *check_details,
                        "This was a focused catalog check only; the design has not been fully validated or approved.",
                    ])),
                })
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
                    "validation_decision": focused.decision, "trace": trace,
                }
            return state
        validation_requested = bool(re.search(
            r"\b(?:complete\s+)?(?:design\s+)?validation\b|\bvalidate\b|"
            r"\bcheck\s+(?:the\s+)?(?:inventory|compatibility|price|budget)\b",
            str(state.get("question", "")), re.IGNORECASE,
        ))
        if result.route == "configuration" and result.design is not None and not validation_requested:
            design = result.design
            if state.get("assembly") is not None:
                assembly = AssemblyConfiguration.model_validate(state["assembly"])
                if assembly.ring_size != design.ring_size or assembly.bracelet_diameter_mm != design.bracelet_diameter_mm:
                    raise ValueError("Assembly dimensions must match the validated design")
            if design.gem != "none":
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
            if unsupported_template_fields(design) and not validation_requested:
                result = result.model_copy(update={
                    "route": "clarification",
                    "clarification": (
                        "The current 3D preview supports a round 5.3 mm gemstone, "
                        "a 2.0 mm wide by 2.5 mm thick band, and four prongs."
                    ),
                    "missing_fields": ["supported_template_dimensions"],
                })
                logger.info("Validation complete | request=%s step=3d.validation.completed outcome=unsupported_dimensions", request_log_id.get())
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
            and result.route in {"configuration", "clarification"}
            and self.model is not None
        ):
            # The brief is server session state. Hand off only accepted direct
            # catalog fields and explicit quantities; unresolved IDs are filled
            # only by the exact catalog evidence dependency in the orchestrator.
            case = complete_case_from_requirements_brief(state.get("requirements_brief"))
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
                detail_lines = []
                for check in validation.decision.check_results:
                    detail = check.message or "No result was produced."
                    if check.check.value == "catalog" and check.catalog_matches:
                        match_details = []
                        for match in check.catalog_matches:
                            if match.status == "matched":
                                match_details.append(f"{match.component_type} ID {match.selected_component_id} matched")
                            else:
                                match_details.append(f"{match.component_type} {match.status}")
                        detail = "; ".join(match_details)
                    elif check.check.value == "inventory" and check.inventory_components:
                        component_details = [
                            f"{item.component_type} {item.component_id}: requested {item.requested_quantity}, available {item.available_quantity}"
                            for item in check.inventory_components
                        ]
                        detail = "; ".join(component_details)
                    detail_lines.append(f"{check.check.value.capitalize()} - {check.status.value}: {detail}")
                customer_detail = "Complete validation was not approved. " + " ".join(detail_lines)
                result = InterpretationResult(
                    route="clarification",
                    clarification=(customer_detail[:1800] + " Approval remains withheld."),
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
        thread_id: str = "default",
        requirements_brief: dict[str, Any] | None = None,
        event_callback=None,
        trusted_validation_inputs: TrustedValidationInputs | None = None,
    ) -> dict[str, Any]:
        self.last_request_succeeded = False
        self.last_request_error = None
        self.last_request_error_type = None
        inputs = {
            "thread_id": thread_id,
            "requirements_brief": requirements_brief,
            "input_safe": False,
            "guard_message": None,
            "conversation_history": conversation_history or [],
            "question": question,
            "current_design": current_design,
            "trusted_validation_inputs": trusted_validation_inputs,
            "validation_decision": None,
            "inventory": inventory,
            "materials": materials,
            "result": None,
            "assembly": None,
            "trace": [],
            "use_local": False,
            "response_mode": "text",
        }
        config = {"configurable": {"thread_id": thread_id}}
        with stream_event_context(event_callback), provider_request_budget():
            try:
                result = self._graph.invoke(inputs, config=config)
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
    thread_id: str = "default"
    requirements_brief: dict[str, Any] | None = None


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
        logger.info("3D request started | request=%s step=3d.started streaming=true", request_id)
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
                "3D request complete | request=%s step=3d.completed route=%s streaming=true",
                request_id, payload.get("route"),
            )
            events.put({"type": "result", "data": payload})
        except Exception as exc:
            safe_error = str(exc) if isinstance(exc, AssistantWorkflowError) else _provider_failure(exc)[1]
            logger.error(
                "3D request failed | request=%s step=3d.failed reason=%s",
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
    logger.info("3D request started | request=%s step=3d.started", request_id)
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
        logger.info("3D request complete | request=%s step=3d.completed route=%s", request_id, interpretation.route)
        return payload
    except Exception as exc:
        safe_error = str(exc) if isinstance(exc, AssistantWorkflowError) else _provider_failure(exc)[1]
        logger.error("3D request failed | request=%s step=3d.failed error_type=%s", request_id, type(exc).__name__)
        status_code = (
            503 if "RAG service is unavailable" in safe_error or "RAG service returned HTTP 503" in safe_error
            else 502
        )
        raise HTTPException(status_code=status_code, detail=safe_error) from exc
    finally:
        request_log_id.reset(request_token)
