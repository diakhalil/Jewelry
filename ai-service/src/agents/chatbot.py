from __future__ import annotations

import json
import logging
import math
import os
import re
import uuid
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, model_validator
from sklearn.feature_extraction.text import TfidfVectorizer

logger = logging.getLogger("uvicorn.error.shecraft.3d")
request_log_id: ContextVar[str] = ContextVar("request_log_id", default="-")
AI_SERVICE_ROOT = Path(__file__).resolve().parents[2]
DOTENV_PATHS = (AI_SERVICE_ROOT / ".env", AI_SERVICE_ROOT.parent / ".env")
for dotenv_path in DOTENV_PATHS:
    load_dotenv(dotenv_path, override=False)
for setting in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL", "OLLAMA_MODEL", "OLLAMA_HOST"):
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


SUPERVISOR_SYSTEM_PROMPT = """
You are the SheCraft supervisor. Route each request using the live conversation state and available evidence.
Do not recognize examples or use fixed answers.

Available agents:
- Customer Requirements Agent: interpret preferences, current-design state, missing fields, and follow-up modifications from evidence. Do not invent preferences or call the generator for unsupported incomplete requests.
- Gemstone Knowledge Agent: retrieve grounded care, durability, symbolism, birthstone, and sizing evidence. Product inventory is separate from gemstone knowledge.
- Jewelry Design Agent: construct an inventory-grounded candidate design. Preserve unchanged parameters across follow-up requests.
- 3D Configuration Agent: receive the validated candidate design and decide, by ReAct reasoning and tool use, whether to call component-library lookup, modular assembly planning, or material/gem appearance mapping.
- Validation Agent: validate component compatibility, dimensions, stock quantity, PBR values, and assembly status before Blender execution.

The 3D Configuration Agent is an independent subagent. Add it to the graph for requests that create or modify a supported jewelry model.
Route knowledge-only questions to the Gemstone Knowledge Agent.
Route unclear requirements to a context-specific clarification rather than executing unnecessary tools.
Preserve the current design on follow-up requests and change only explicitly requested fields.
Gemini or another configured LLM enables enhanced ReAct reasoning. If no LLM is configured, use the local evidence-based fallback: live inventory, component manifest, TF-IDF routing, and RAG evidence. Never claim that an unavailable provider or generated asset exists.
Never return API keys, provider secrets, private chain-of-thought, or raw credential values in messages or traces.
"""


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
"""


class SupervisorDecision(BaseModel):
    route: Literal["knowledge", "jewelry_design", "clarification"]
    reasoning: str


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
    route: Literal["knowledge", "configuration", "clarification"]
    answer: str | None = None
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
    logger.info("request=%s step=3d.component_lookup.started", request_log_id.get())
    matches = _compatible_components(CandidateJewelryDesign.model_validate(design))
    if not matches:
        raise ValueError("No approved component supports the requested configuration")
    logger.info("request=%s step=3d.component_lookup.completed components=%s", request_log_id.get(), len(matches))
    return matches


def plan_assembly(design: dict[str, Any], components: list[dict[str, Any]]) -> AssemblyConfiguration:
    logger.info("request=%s step=3d.assembly_planner.started", request_log_id.get())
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
    logger.info("request=%s step=3d.assembly_planner.completed transforms=%s", request_log_id.get(), len(transforms))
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
    logger.info("request=%s step=3d.material_mapper.started", request_log_id.get())
    metal, gem = _appearance_materials(CandidateJewelryDesign.model_validate(design))
    logger.info("request=%s step=3d.material_mapper.completed", request_log_id.get())
    return {
        "metal_material": metal.model_dump(),
        "gemstone_material": gem.model_dump() if gem else None,
    }


class AgentState(BaseModel):
    question: str
    thread_id: str = "default"
    conversation_history: list[dict[str, str]] = Field(default_factory=list)
    current_design: dict[str, Any] | None = None
    inventory: list[dict[str, Any]] = Field(default_factory=list)
    materials: list[dict[str, Any]] = Field(default_factory=list)
    result: InterpretationResult | None = None
    assembly: AssemblyConfiguration | None = None
    trace: list[dict[str, Any]] = Field(default_factory=list)
    retry_count: int = 0
    llm_enabled: bool = False
    use_local: bool = False
    supervisor_route: Literal["knowledge", "jewelry_design", "clarification"] | None = None
    supervisor_reasoning: str | None = None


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


def _validation_route(state: dict[str, Any] | AgentState) -> str:
    value = _state_to_dict(state)
    result = value.get("result")
    route = result.route if hasattr(result, "route") else (
        result.get("route") if isinstance(result, dict) else None
    )
    if (
        route == "clarification"
        and value.get("retry_count", 0) == 0
        and value.get("llm_enabled")
    ):
        return "3d_react"
    return "end"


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
                self.model_name = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip()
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
        self._graph = self._build_graph()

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

    def _build_graph(self) -> Any:
        try:
            from langgraph.graph import END, START, StateGraph
            from langgraph.checkpoint.memory import MemorySaver
        except Exception as exc:
            raise RuntimeError(f"LangGraph is unavailable: {exc}") from exc

        graph = StateGraph(AgentState)
        graph.add_node("supervisor", self._supervisor)
        graph.add_node("3d_react", self._react)
        graph.add_node("3d_local", self._local_fallback)
        graph.add_node("validation", self._validate)
        graph.add_edge(START, "supervisor")
        graph.add_conditional_edges(
            "supervisor",
            lambda state: (
                "3d_react" if _state_to_dict(state).get("llm_enabled") and _state_to_dict(state).get("supervisor_route") == "jewelry_design"
                else "3d_local" if _state_to_dict(state).get("supervisor_route") == "jewelry_design"
                else "end"
            ),
            {"3d_react": "3d_react", "3d_local": "3d_local", "end": END},
        )
        graph.add_edge("3d_react", "validation")
        graph.add_edge("3d_local", "validation")
        graph.add_conditional_edges(
            "validation",
            _validation_route,
            {"3d_react": "3d_react", "end": END},
        )
        return graph.compile(checkpointer=MemorySaver())

    def _supervisor(self, state: dict[str, Any]) -> dict[str, Any]:
        state = _state_to_dict(state)
        provider = "local" if self.model is None or state["use_local"] else self.provider
        logger.info("request=%s step=supervisor.started provider=%s", request_log_id.get(), provider)
        if self.model is None or state["use_local"]:
            return self._local_supervisor(state)
        structured = self.model.with_structured_output(SupervisorDecision)
        prompt = (
            SUPERVISOR_SYSTEM_PROMPT
            + "\nLive request: "
            + state["question"]
            + "\nCurrent design: "
            + json.dumps(state.get("current_design"))
            + "\nRecent conversation: "
            + json.dumps(state["conversation_history"])
        )
        decision = structured.invoke(prompt)
        logger.info("request=%s step=supervisor.routed route=%s", request_log_id.get(), decision.route)
        trace = [{"stage": "supervisor.route", "tool": "supervisor_decision", "status": "completed", "route": decision.route}]
        result = None
        if decision.route != "jewelry_design":
            result = InterpretationResult(
                route="knowledge" if decision.route == "knowledge" else "clarification",
                answer=None,
                clarification=decision.reasoning if decision.route == "clarification" else None,
            )
        return {
            **state,
            "llm_enabled": True,
            "supervisor_route": decision.route,
            "supervisor_reasoning": decision.reasoning,
            "trace": trace,
            "result": result,
        }

    @staticmethod
    def _nearest_text(query: str, candidates: list[str]) -> tuple[str | None, float]:
        candidates = [candidate for candidate in candidates if candidate.strip()]
        if not candidates:
            return None, 0.0
        vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True)
        matrix = vectorizer.fit_transform([query, *candidates])
        scores = (matrix[1:] @ matrix[0].T).toarray().ravel()
        index = int(scores.argmax())
        return candidates[index], float(scores[index])

    def _local_supervisor(self, state: dict[str, Any]) -> dict[str, Any]:
        state = _state_to_dict(state)
        question = state["question"]
        knowledge_candidates = [
            "gemstone care cleaning durability symbolism birthstone everyday wear measure ring size sizing",
            "jewelry care gemstone hardness setting maintenance sizing guide",
        ]
        design_candidates = [
            "generate create design make build ring bracelet jewelry model 3d",
            "change customize metal gemstone size ring size band setting",
        ]
        _, knowledge_score = self._nearest_text(question, knowledge_candidates)
        _, design_score = self._nearest_text(question, design_candidates)
        route = "knowledge" if knowledge_score > design_score else "jewelry_design"
        logger.info("request=%s step=supervisor.routed route=%s", request_log_id.get(), route)
        trace = [{
            "stage": "supervisor.route",
            "tool": "local_semantic_routing",
            "status": "completed",
            "route": route,
        }]
        return {
            **state,
            "llm_enabled": False,
            "supervisor_route": route,
            "supervisor_reasoning": "Routed by the local semantic evidence index.",
            "trace": trace,
            "result": InterpretationResult(route="knowledge") if route == "knowledge" else None,
        }

    def _local_fallback(self, state: dict[str, Any]) -> dict[str, Any]:
        state = _state_to_dict(state)
        logger.info("request=%s step=3d.local_evidence.started", request_log_id.get())
        question = str(state["question"])
        inventory = state.get("inventory", [])
        materials = state.get("materials", [])
        manifest = load_manifest()
        trace = list(state["trace"])

        kind_labels = ["ring", "bracelet"]
        kind, kind_score = self._nearest_text(question, kind_labels)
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
        style_label, style_score = self._nearest_text(question, style_candidates)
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
        gem_label, gem_score = self._nearest_text(question, sorted(supported_gems))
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
        metal_label, metal_score = self._nearest_text(question, metal_labels)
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
        cut_label, cut_score = self._nearest_text(question, cut_labels)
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
                    "request=%s step=3d.clarification fields=%s",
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
            components = self.component_lookup_tool.invoke({"design": design})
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
            assembly = self.assembly_planner_tool.invoke({"design": design, "components": components})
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
        mapped = self.material_mapper_tool.invoke({"design": design})
        assembly_payload = assembly.model_dump() if hasattr(assembly, "model_dump") else dict(assembly)
        assembly_payload["metal_material"] = mapped["metal_material"]
        assembly_payload["gemstone_material"] = mapped["gemstone_material"]
        assembly = AssemblyConfiguration.model_validate(assembly_payload)
        trace.append({"stage": "3d.material_mapper", "tool": "material_gem_appearance_mapper", "status": "completed"})

        result = InterpretationResult(route="configuration", design=CandidateJewelryDesign.model_validate(design))
        return {**state, "trace": trace, "result": result, "assembly": assembly}

    def _react(self, state: dict[str, Any]) -> dict[str, Any]:
        state = _state_to_dict(state)
        logger.info("request=%s step=3d.react.started provider=%s", request_log_id.get(), self.provider)
        if self.model is None:
            raise RuntimeError("No configured LLM: set GEMINI_API_KEY or OLLAMA_MODEL")
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from langgraph.prebuilt import create_react_agent

        react_agent = create_react_agent(
            self.model,
            tools=[self.component_lookup_tool, self.assembly_planner_tool, self.material_mapper_tool],
            prompt=THREE_D_SYSTEM_PROMPT,
        )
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
        response = react_agent.invoke({"messages": [HumanMessage(content=evidence_prompt)]})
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
        structured = self.model.with_structured_output(InterpretationResult)
        prompt = (
            THREE_D_SYSTEM_PROMPT
            + "\nUse this ReAct evidence and tool observations to return InterpretationResult.\n"
            + evidence_prompt
            + "\nTool observations:\n"
            + json.dumps([
                {"tool": item["tool"], "status": item["status"]}
                for item in trace
                if item["stage"].startswith("3d.react")
            ])
        )
        result = structured.invoke(prompt)
        assembly = AssemblyConfiguration.model_validate(assembly_payload) if assembly_payload else None
        return {
            **state,
            "result": result,
            "trace": trace,
            "assembly": assembly,
        }

    def _validate(self, state: dict[str, Any]) -> dict[str, Any]:
        state = _state_to_dict(state)
        logger.info("request=%s step=3d.validation.started", request_log_id.get())
        result = (
            InterpretationResult.model_validate(state["result"])
            if isinstance(state.get("result"), dict)
            else state["result"]
        )
        retry_count = int(state.get("retry_count", 0))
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
                    logger.info("request=%s step=3d.validation.completed outcome=insufficient_inventory", request_log_id.get())
                    return {**state, "result": result, "assembly": None, "retry_count": retry_count + 1}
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
                logger.info("request=%s step=3d.validation.completed outcome=unsupported_dimensions", request_log_id.get())
                return {**state, "result": result, "assembly": None, "retry_count": retry_count + 1}
        if result.route == "configuration" and result.design is not None and state.get("assembly") is None:
            result = result.model_copy(update={
                "route": "clarification",
                "clarification": "A compatible 3D assembly could not be planned from the approved components.",
                "missing_fields": ["assembly_configuration"],
            })
            logger.info("request=%s step=3d.validation.completed outcome=missing_assembly", request_log_id.get())
            return {**state, "result": result, "retry_count": retry_count + 1}
        logger.info("request=%s step=3d.validation.completed outcome=%s", request_log_id.get(), result.route)
        return {**state, "result": result, "retry_count": retry_count}

    def invoke(
        self,
        question: str,
        current_design: dict[str, Any] | None,
        inventory: list[dict[str, Any]],
        materials: list[dict[str, Any]],
        conversation_history: list[dict[str, str]] | None = None,
        thread_id: str = "default",
    ) -> dict[str, Any]:
        self.last_request_succeeded = False
        self.last_request_error = None
        inputs = {
            "thread_id": thread_id,
            "conversation_history": conversation_history or [],
            "question": question,
            "current_design": current_design,
            "inventory": inventory,
            "materials": materials,
            "result": None,
            "assembly": None,
            "retry_count": 0,
            "use_local": False,
        }
        config = {"configurable": {"thread_id": thread_id}}
        try:
            result = self._graph.invoke(inputs, config=config)
            if self.model is not None:
                self.last_request_succeeded = True
            return result
        except Exception as exc:
            if self.model is not None:
                self.last_request_error = _sanitized_provider_error(exc, self._api_key)
                logger.error(
                    "request=%s step=3d.provider_fallback provider=%s model=%s reason=%s detail=%s",
                    request_log_id.get(),
                    self.provider,
                    self.model_name,
                    type(exc).__name__,
                    self.last_request_error,
                )
                return self._graph.invoke({**inputs, "use_local": True}, config=config)
            raise


class ConfigurationRequest(BaseModel):
    question: str
    current_design: dict[str, Any] | None = None
    inventory: list[dict[str, Any]] = Field(default_factory=list)
    materials: list[dict[str, Any]] = Field(default_factory=list)
    conversation_history: list[dict[str, str]] = Field(default_factory=list)
    thread_id: str = "default"


app = FastAPI(title="SheCraft 3D Chatbot", version="1.0.0")
configuration_agent: ConfigurationAgent | None = None


def _get_configuration_agent() -> ConfigurationAgent:
    global configuration_agent
    if configuration_agent is None:
        configuration_agent = ConfigurationAgent()
    return configuration_agent


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", **_get_configuration_agent().provider_status}


@app.post("/v1/3d/configure")
def configure_3d(
    body: ConfigurationRequest,
    x_request_id: str | None = Header(default=None),
) -> dict[str, Any]:
    try:
        request_id = str(uuid.UUID(x_request_id)) if x_request_id else str(uuid.uuid4())
    except ValueError:
        request_id = str(uuid.uuid4())
    request_token = request_log_id.set(request_id)
    logger.info("request=%s step=3d.started", request_id)
    try:
        result = _get_configuration_agent().invoke(
            body.question,
            body.current_design,
            body.inventory,
            body.materials,
            body.conversation_history,
            body.thread_id,
        )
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
        payload["tool_calls"] = [
            {"name": item["tool"], "stage": item["stage"], "status": item["status"]}
            for item in result.get("trace", [])
        ]
        logger.info("request=%s step=3d.completed route=%s", request_id, interpretation.route)
        return payload
    except Exception as exc:
        safe_error = _sanitized_provider_error(
            exc,
            os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
        )
        logger.error("request=%s step=3d.failed reason=%s detail=%s", request_id, type(exc).__name__, safe_error)
        raise HTTPException(status_code=502, detail=safe_error) from exc
    finally:
        request_log_id.reset(request_token)
