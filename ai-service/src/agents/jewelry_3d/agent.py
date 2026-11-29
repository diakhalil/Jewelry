from __future__ import annotations

import json
import math
import os
import re
import uuid
from contextlib import asynccontextmanager
from queue import Queue
from pathlib import Path
from threading import Thread
from typing import Any, Literal

from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from ..guards.input_guard import inspect_user_message
from ..guards.output_guard import sanitize_data, sanitize_sources, sanitize_text, sanitize_trace
from .logging import agent_logging, logger, request_log_id
from ..db_agent.agent import answer_database_question
from ..rag_agent.agent import answer_with_react, retrieve_and_answer
from ..requirements_agent.agent import update_requirements
from ..shared.logging import invoke_tool_logged, stream_event_context
from ..shared.react import run_react_agent
from ..shared.state import AgentState
from ..supervisor.graph import build_assistant_graph
from ..supervisor.supervisor import decide_route, nearest_text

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


THREE_D_SYSTEM_PROMPT = """
You are the SheCraft 3D Configuration subagent.
You receive a current candidate design and live inventory data. Use ReAct reasoning:
1. Think about what is missing or unsupported.
2. Select only the LangChain tools that are necessary.
3. Observe tool evidence.
4. Continue or finish with a validated configuration.

Available tools:
- component_3d_library_lookup
- modular_3d_assembly_planner
- material_gem_appearance_mapper

Tool inputs use a validated design object. Use exact values:
- kind: ring or bracelet
- style: solitaire, tennis, or plain
- metal: gold, silver, or rose-gold
- gem: diamond, sapphire, ruby, emerald, or none
- gemstone_shape: round, oval, princess, or pear
Preserve these canonical values when calling tools; do not substitute display labels.
Never call a tool by keyword matching or a fixed request pattern. Never invent component IDs, asset paths, inventory, dimensions, or PBR values.
Only assembly configurations derived from component-manifest evidence and inventory may proceed to Blender.
Return clarification if required fields or compatible components are unavailable.
Preserve unchanged parameters for follow-up modifications.
The existing Blender template supports round gemstones at 5.3 mm, a 2.0 mm band width, a 2.5 mm band thickness, and four prongs. If the request requires a different value for one of these fields, ask for a supported alternative instead of claiming the preview will match.
For tennis designs, collect the metal, diamond color, stone count, and ring size or bracelet diameter. Return clarification with draft preferences and options while collecting them. Summarize the design and ask for confirmation before generating. Follow-up edits retain the other preferences.
With no configured LLM, this subagent uses the same live tools through the local semantic fallback. The fallback must still return real component evidence and a Pydantic-validated assembly.
Never expose API keys or secrets in tool inputs, traces, answers, or logs.
Return the final result using the InterpretationResult schema. Use route="configuration" only when
the requested design is supported and its assembly is validated; otherwise return a clarification.
"""


class CandidateJewelryDesign(BaseModel):
    kind: Literal["ring", "bracelet"]
    style: Literal["solitaire", "tennis", "plain"]
    metal: Literal["gold", "silver", "rose-gold"]
    gem: Literal["diamond", "sapphire", "ruby", "emerald", "none"] = "none"
    gemstone_shape: Literal["round", "oval", "princess", "pear"] = "round"
    gemstone_size_mm: float = Field(default=5.3, ge=4.0, le=12.0)
    band_width_mm: float = Field(default=2.0, ge=1.5, le=8.0)
    band_thickness_mm: float = Field(default=2.5, ge=1.0, le=3.5)
    prong_count: int = Field(default=4, ge=4, le=6)
    stone_count: int = Field(default=1, ge=1, le=32)
    diamond_color: Literal["white", "pink", "blue", "yellow", "green"] = "white"
    ring_size: float | None = Field(default=None, ge=3.0, le=13.0)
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
    ring_size: float | None = None
    bracelet_diameter_mm: float | None = None
    band_width_mm: float
    band_thickness_mm: float
    gemstone_size_mm: float
    transforms: list[ComponentTransform]
    metal_material: MaterialProperties
    gemstone_material: MaterialProperties | None = None


class InterpretationResult(BaseModel):
    route: Literal["knowledge", "database", "requirements", "configuration", "clarification"]
    answer: str | None = None
    sources: list[dict[str, Any]] = Field(default_factory=list)
    response_mode: Literal["text", "image", "both"] | None = None
    design: CandidateJewelryDesign | None = None
    draft: dict[str, Any] | None = None
    options: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    clarification: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)


class DesignToolInput(BaseModel):
    design: CandidateJewelryDesign


class AssemblyPlannerToolInput(BaseModel):
    design: CandidateJewelryDesign
    components: list[dict[str, Any]]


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
    radius_mm = 9.5
    if parsed.kind == "ring" and parsed.ring_size is not None:
        radius_mm = (11.63 + 0.8128 * parsed.ring_size) / 2 + 1.0
    elif parsed.kind == "bracelet" and parsed.bracelet_diameter_mm is not None:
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


def _review_tennis_design(
    question: str, design: dict[str, Any], previous: dict[str, Any], selected: dict[str, Any],
) -> InterpretationResult | None:
    sizing_field = "ring_size" if design["kind"] == "ring" else "bracelet_diameter_mm"
    fields = (
        ("metal", "Which metal would you like?", ["Gold", "Silver", "Rose gold"]),
        ("diamond_color", "What color would you like the diamonds to be?", ["White", "Pink", "Blue", "Yellow", "Green"]),
        ("stone_count", "How many stones would you like around the tennis band? Choose 8 to 32.", ["12 stones", "20 stones", "28 stones"]),
        (sizing_field, "What US ring size should I use?" if sizing_field == "ring_size" else "What inner diameter should the bracelet have?",
         ["US size 6", "US size 7", "US size 8"] if sizing_field == "ring_size" else ["55 mm", "60 mm", "65 mm"]),
    )
    draft = {**design, **{field: selected.get(field) for field, _, _ in fields}}
    if draft["stone_count"] is not None and not 8 <= draft["stone_count"] <= 32:
        draft["stone_count"] = None
    if draft["ring_size"] is not None and not (3 <= draft["ring_size"] <= 13 and draft["ring_size"] * 2 % 1 == 0):
        draft["ring_size"] = None
    if draft["bracelet_diameter_mm"] is not None and not 50 <= draft["bracelet_diameter_mm"] <= 80:
        draft["bracelet_diameter_mm"] = None
    for field, prompt, options in fields:
        if draft[field] is None:
            return InterpretationResult(
                route="clarification", draft=draft, missing_fields=[field], clarification=prompt, options=options,
            )
    if previous.get("awaiting_confirmation") and question.lower().strip(" .!?") in {"generate it", "yes", "confirm"}:
        return None
    sizing = f"US size {draft[sizing_field]:g}" if sizing_field == "ring_size" else f"{draft[sizing_field]:g} mm inner diameter"
    summary = f"{draft['metal'].replace('-', ' ')} tennis {draft['kind']} with {draft['stone_count']} {draft['diamond_color']} diamonds, {sizing}"
    return InterpretationResult(
        route="clarification",
        draft={**draft, "awaiting_confirmation": True},
        clarification=f"Your design is a {summary}. Shall I generate it?",
        options=["Generate it"],
    )


class ConfigurationAgent:
    """LangGraph wrapper around three real LangChain tools."""

    def __init__(self) -> None:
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
        local_only = os.getenv("THREE_D_LOCAL_ONLY") == "1"
        self._api_key = "" if local_only else os.getenv("GEMINI_API_KEY", "").strip()
        try:
            if self._api_key:
                self.provider = "gemini"
                self.model_name = (os.getenv("GEMINI_MODEL") or os.getenv("REQUIREMENTS_MODEL") or DEFAULT_GEMINI_MODEL).strip()
                from langchain_google_genai import ChatGoogleGenerativeAI
                self.model = ChatGoogleGenerativeAI(
                    model=self.model_name,
                    google_api_key=self._api_key,
                    temperature=0,
                    timeout=8,
                    max_retries=0,
                )
            elif not local_only and os.getenv("OLLAMA_MODEL", "").strip():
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
            self.provider_error = _sanitized_provider_error(exc, self._api_key)
            logger.error(
                "Could not initialize configured %s provider model=%s (%s): %s",
                self.provider,
                self.model_name,
                type(exc).__name__,
                self.provider_error,
            )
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
        response = update_requirements(
            values["question"],
            values.get("requirements_brief"),
            values.get("conversation_history", []),
            None if values.get("use_local") else self.model,
        )
        brief = response["brief"]
        trace = list(values.get("trace", []))
        trace.append({
            "stage": "requirements.agent",
            "tool": "customer_requirements_specialist",
            "status": "completed",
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

        model = None if state.use_local else self.model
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

    def _run_specialist(self, state: dict[str, Any]) -> dict[str, Any]:
        """Run the configured ReAct specialist or its local fallback implementation."""
        if self.model is not None and not state.get("use_local", False):
            return self._react(state)
        return self._local_fallback(state)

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
                    "answer": "I couldn't query the live jewelry database. Check that MySQL is running and the database settings in BackEnd/.env are correct.",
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
        state = _state_to_dict(state)
        logger.info("ReAct agent started | request=%s step=3d.react.started provider=%s", request_log_id.get(), self.provider)
        if self.model is None:
            raise RuntimeError("No configured LLM: set GEMINI_API_KEY or OLLAMA_MODEL")
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

        evidence_prompt = (
            f"Customer request: {state['question']}\n"
            f"Current design: {json.dumps(state.get('current_design'))}\n"
            f"Recent conversation: {json.dumps(state['conversation_history'])}\n"
            f"Available inventory: {json.dumps(state.get('inventory', [])[:200])}\n"
            f"Available materials: {json.dumps(state.get('materials', [])[:100])}\n"
            f"Approved component manifest: {json.dumps(load_manifest())}\n"
            "For a ring, always include ring_size. Use 7.0 unless the user explicitly requests another supported US size 3-13.\n"
            "For a bracelet, include bracelet_diameter_mm. Use 60.0 unless the user specifies a supported 50-80 mm diameter.\n"
            "The supported 3D template uses round 5.3 mm gemstones, 2.0 mm band width, 2.5 mm band thickness, and four prongs.\n"
            "Use only tools required to satisfy this request. Do not force every tool."
        )
        response = run_react_agent(
            model=self.model,
            tools=[self.component_lookup_tool, self.assembly_planner_tool, self.material_mapper_tool],
            system_prompt=THREE_D_SYSTEM_PROMPT,
            user_message=HumanMessage(content=evidence_prompt),
            agent_name="jewelry_3d",
            response_format=InterpretationResult,
        )
        messages = response.get("messages", [])
        trace = list(state["trace"])
        assembly_payload = None
        mapped_materials = None
        for message in messages:
            if isinstance(message, AIMessage):
                for call in getattr(message, "tool_calls", []) or []:
                    trace.append({
                        "stage": "3d.react_tool_call",
                        "tool": call.get("name"),
                        "status": "invoked",
                        "tool_input": call.get("args", {}),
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
                    "status": "completed",
                    "tool_result": value,
                })
                if isinstance(value, dict):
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
            raise RuntimeError("3D ReAct agent did not return a structured InterpretationResult.")
        assembly = AssemblyConfiguration.model_validate(assembly_payload) if assembly_payload else None
        return {
            **state,
            "result": result,
            "trace": trace,
            "assembly": assembly,
        }

    def _validate(self, state: dict[str, Any]) -> dict[str, Any]:
        state = _state_to_dict(state)
        logger.info("Validation started | request=%s step=3d.validation.started", request_log_id.get())
        result = (
            InterpretationResult.model_validate(state["result"])
            if isinstance(state.get("result"), dict)
            else state["result"]
        )
        if result.route == "configuration" and result.design is not None:
            design = result.design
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
            unsupported = (
                design.gemstone_shape != "round"
                or design.gemstone_size_mm != 5.3
                or design.band_width_mm != 2.0
                or design.band_thickness_mm != 2.5
                or design.prong_count != 4
            )
            if unsupported:
                result = result.model_copy(update={
                    "route": "clarification",
                    "clarification": (
                        "The current Blender template supports a round 5.3 mm gemstone, "
                        "a 2.0 mm wide by 2.5 mm thick band, and four prongs."
                    ),
                    "missing_fields": ["supported_template_dimensions"],
                })
                logger.info("Validation complete | request=%s step=3d.validation.completed outcome=unsupported_dimensions", request_log_id.get())
                return {**state, "result": result, "assembly": None}
        if result.route == "configuration" and result.design is not None and state.get("assembly") is None:
            result = result.model_copy(update={
                "route": "clarification",
                "clarification": "A compatible 3D assembly could not be planned from the approved components.",
                "missing_fields": ["assembly_configuration"],
            })
            logger.info("Validation complete | request=%s step=3d.validation.completed outcome=missing_assembly", request_log_id.get())
            return {**state, "result": result}
        logger.info("Validation complete | request=%s step=3d.validation.completed outcome=%s", request_log_id.get(), result.route)
        return {**state, "result": result}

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
    ) -> dict[str, Any]:
        self.last_request_succeeded = False
        self.last_request_error = None
        inputs = {
            "thread_id": thread_id,
            "requirements_brief": requirements_brief,
            "input_safe": False,
            "guard_message": None,
            "conversation_history": conversation_history or [],
            "question": question,
            "current_design": current_design,
            "inventory": inventory,
            "materials": materials,
            "result": None,
            "assembly": None,
            "trace": [],
            "use_local": False,
            "response_mode": "text",
        }
        config = {"configurable": {"thread_id": thread_id}}
        with stream_event_context(event_callback):
            try:
                result = self._graph.invoke(inputs, config=config)
                if self.model is not None:
                    self.last_request_succeeded = True
                return result
            except Exception as exc:
                if self.model is not None:
                    self.last_request_error = _sanitized_provider_error(exc, self._api_key)
                    logger.error(
                        "Provider fallback | request=%s step=3d.provider_fallback provider=%s model=%s reason=%s detail=%s",
                        request_log_id.get(),
                        self.provider,
                        self.model_name,
                        type(exc).__name__,
                        self.last_request_error,
                    )
                    return self._graph.invoke({**inputs, "use_local": True}, config=config)
                raise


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
            safe_error = _sanitized_provider_error(
                exc, os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
            )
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
        safe_error = _sanitized_provider_error(
            exc,
            os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
        )
        logger.error("3D request failed | request=%s step=3d.failed reason=%s detail=%s", request_id, type(exc).__name__, safe_error)
        status_code = (
            503 if "RAG service is unavailable" in safe_error or "RAG service returned HTTP 503" in safe_error
            else 502
        )
        raise HTTPException(status_code=status_code, detail=safe_error) from exc
    finally:
        request_log_id.reset(request_token)
