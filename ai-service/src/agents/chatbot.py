from __future__ import annotations

import json
import logging
import math
import os
import re
import uuid
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, model_validator
from sklearn.feature_extraction.text import TfidfVectorizer

logger = logging.getLogger("uvicorn.error.shecraft.3d")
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


def lookup_components(design: dict[str, Any]) -> list[dict[str, Any]]:
    parsed = CandidateJewelryDesign.model_validate(design)
    manifest = load_manifest()
    kind = parsed.kind
    style = parsed.style
    metal = parsed.metal
    gem = parsed.gem
    matches = []
    for component in manifest["components"]:
        if kind == "ring" and component["component_id"] == "SC-BAND-BANGLE-01":
            continue
        if kind == "bracelet" and component["component_id"] == "SC-BAND-RING-01":
            continue
        if style not in component["supported_styles"]:
            continue
        if metal not in component["supported_materials"] and gem not in component["supported_materials"]:
            continue
        matches.append(component)
    if not matches:
        raise ValueError("No approved component supports the requested configuration")
    return matches


def plan_assembly(design: dict[str, Any], components: list[dict[str, Any]]) -> AssemblyConfiguration:
    parsed = CandidateJewelryDesign.model_validate(design)
    radius_mm = 9.5
    if parsed.kind == "ring" and parsed.ring_size is not None:
        radius_mm = (11.63 + 0.8128 * parsed.ring_size) / 2 + 1.0
    elif parsed.kind == "bracelet" and parsed.bracelet_diameter_mm is not None:
        radius_mm = parsed.bracelet_diameter_mm / 2 + 1.7

    band_id = "SC-BAND-RING-01" if parsed.kind == "ring" else "SC-BAND-BANGLE-01"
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
                component_id="SC-SETTING-PRONG-01",
                position_mm=[0.0, 0.0, round(setting_offset_z, 3)],
                rotation_deg=[0.0, 0.0, 0.0],
                scale=[1.0, 1.0, 1.0],
                parent_id=band_id,
                attachment_point="band-setting-gallery",
            )
        )
        if parsed.style == "tennis":
            spacing = math.tau * (radius_mm + 1.0) / parsed.stone_count
            for index in range(parsed.stone_count):
                angle = math.tau * index / parsed.stone_count
                transforms.append(
                    ComponentTransform(
                        component_id="SC-GEM-ROUND-01",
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
                    component_id="SC-GEM-ROUND-01",
                    position_mm=[0.0, 0.0, round(setting_offset_z + 12.56, 3)],
                    rotation_deg=[0.0, 0.0, 0.0],
                    scale=[parsed.gemstone_size_mm / 5.3, parsed.gemstone_size_mm / 5.3, parsed.gemstone_size_mm / 5.3],
                    parent_id="SC-SETTING-PRONG-01",
                    attachment_point="gemstone-girdle",
                )
            )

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
    return AssemblyConfiguration(
        ring_size=parsed.ring_size,
        bracelet_diameter_mm=parsed.bracelet_diameter_mm,
        band_width_mm=parsed.band_width_mm,
        band_thickness_mm=parsed.band_thickness_mm,
        gemstone_size_mm=parsed.gemstone_size_mm,
        transforms=transforms,
        metal_material=metal,
        gemstone_material=gem,
    )


def plan_assembly_tool(design: dict[str, Any], components: list[dict[str, Any]]) -> dict[str, Any]:
    return plan_assembly(design, components).model_dump()


def map_material_and_gem_appearance(design: dict[str, Any]) -> dict[str, Any]:
    components = lookup_components(design)
    assembly = plan_assembly(design, components)
    return {
        "metal_material": assembly.metal_material.model_dump(),
        "gemstone_material": assembly.gemstone_material.model_dump() if assembly.gemstone_material else None,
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
    supervisor_route: Literal["knowledge", "jewelry_design", "clarification"] | None = None
    supervisor_reasoning: str | None = None


def _state_to_dict(state: dict[str, Any] | AgentState) -> dict[str, Any]:
    if isinstance(state, AgentState):
        return state.model_dump()
    return dict(state)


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
        self._api_key = os.getenv("GEMINI_API_KEY", "").strip()
        try:
            if self._api_key:
                self.provider = "gemini"
                self.model_name = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip()
                from langchain_google_genai import ChatGoogleGenerativeAI
                self.model = ChatGoogleGenerativeAI(
                    model=self.model_name,
                    google_api_key=self._api_key,
                    temperature=0,
                )
            elif os.getenv("OLLAMA_MODEL", "").strip():
                self.provider = "ollama"
                self.model_name = os.getenv("OLLAMA_MODEL", "").strip()
                from langchain_ollama import ChatOllama
                self.model = ChatOllama(
                    model=self.model_name,
                    base_url=os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434"),
                    temperature=0,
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
                "failed" if self.last_request_error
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
        if self.provider_error:
            raise RuntimeError(
                f"Configured {self.provider} provider could not initialize: {self.provider_error}"
            )
        if self.model is None:
            return self._local_supervisor(state)
        structured = self.model.with_structured_output(SupervisorDecision)
        prompt = (
            SUPERVISOR_SYSTEM_PROMPT
            + "\nLive request: "
            + state["question"]
            + "\nCurrent design: "
            + json.dumps(state.get("current_design"))
        )
        decision = structured.invoke(prompt)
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
            "gemstone care cleaning durability symbolism birthstone everyday wear ring sizing",
            "jewelry care gemstone hardness setting maintenance sizing guide",
        ]
        design_candidates = [
            "generate create design make build ring bracelet jewelry model 3d",
            "change customize metal gemstone size ring size band setting",
        ]
        knowledge_label, knowledge_score = self._nearest_text(question, knowledge_candidates)
        design_label, design_score = self._nearest_text(question, design_candidates)
        trace = [{
            "stage": "supervisor.route",
            "tool": "local_semantic_routing",
            "status": "completed",
            "route": "knowledge" if knowledge_score > design_score else "jewelry_design",
        }]
        return {
            **state,
            "llm_enabled": False,
            "supervisor_route": "knowledge" if knowledge_score > design_score else "jewelry_design",
            "supervisor_reasoning": "Routed by the local semantic evidence index.",
            "trace": trace,
        }

    def _local_fallback(self, state: dict[str, Any]) -> dict[str, Any]:
        state = _state_to_dict(state)
        question = str(state["question"])
        inventory = state.get("inventory", [])
        materials = state.get("materials", [])
        manifest = load_manifest()
        trace = list(state["trace"])

        kind_labels = ["ring", "bracelet"]
        kind, kind_score = self._nearest_text(question, kind_labels)
        current = dict(state.get("current_design") or {})
        if kind_score < 0.08:
            kind = current.get("kind")
        if kind is None:
            kind = "ring"

        supported_styles = sorted({
            style
            for component in manifest["components"]
            if (kind == "ring" and component["component_id"] != "SC-BAND-BANGLE-01")
            or (kind == "bracelet" and component["component_id"] != "SC-BAND-RING-01")
            for style in component["supported_styles"]
        })
        style_labels = {
            "solitaire": "one center gemstone solitaire",
            "tennis": "many stones around tennis band",
            "plain": "plain band without stones",
        }
        style_candidates = [style_labels.get(style, style) for style in supported_styles]
        style_label, style_score = self._nearest_text(question, style_candidates)
        style = supported_styles[style_candidates.index(style_label)] if style_label in style_candidates else current.get("style", "solitaire")
        if style_score < 0.08:
            style = current.get("style", "solitaire")

        available_gems = [
            {
                **row,
                "_label": " ".join(str(row.get(field, "")) for field in ("gem", "cut", "color", "purity")),
            }
            for row in inventory
            if int(row.get("qty", 0) or 0) > 0
            and str(row.get("gem", "")).casefold() in {"diamond", "sapphire", "ruby", "emerald"}
        ]
        gem_labels = [row["_label"] for row in available_gems]
        gem_label, gem_score = self._nearest_text(question, gem_labels)
        gem_row = next((row for row in available_gems if row["_label"] == gem_label), None)
        gem = current.get("gem")
        if gem_row is not None and gem_score >= 0.10:
            gem = str(gem_row["gem"]).casefold()
        gem = gem or (str(gem_row["gem"]).casefold() if gem_row else "none")
        if style == "plain":
            gem = "none"

        metal_labels = [
            " ".join(str(row.get(field, "")) for field in ("metal", "materialID"))
            for row in materials
            if row.get("metal")
        ]
        metal_label, metal_score = self._nearest_text(question, metal_labels)
        metal_text = metal_label or ""
        metal = current.get("metal")
        if metal_score >= 0.10:
            if "rose" in metal_text.casefold():
                metal = "rose-gold"
            elif "silver" in metal_text.casefold():
                metal = "silver"
            elif "gold" in metal_text.casefold():
                metal = "gold"
        metal = metal or "gold"

        size_match = re.search(r"\bus\s*(?:ring\s*)?size\s*(\d+(?:\.\d+)?)", question, re.I)
        ring_size = float(size_match.group(1)) if size_match else current.get("ring_size", 7.0)
        diameter_match = re.search(r"(?:diameter|inner diameter)[^\d]*(\d+(?:\.\d+)?)\s*mm", question, re.I)
        bracelet_diameter = float(diameter_match.group(1)) if diameter_match else current.get("bracelet_diameter_mm", 60.0)

        count_match = re.search(r"(\d+)\s*(?:stones|diamonds|gems)", question, re.I)
        stone_count = int(count_match.group(1)) if count_match else current.get("stone_count", 20 if style == "tennis" else 1)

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
        gemstone_size = float(gem_size_match.group(1)) if gem_size_match else current.get("gemstone_size_mm", 5.3)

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
            "stone_count": stone_count,
            "diamond_color": current.get("diamond_color", "white"),
            "ring_size": ring_size if kind == "ring" else None,
            "bracelet_diameter_mm": bracelet_diameter if kind == "bracelet" else None,
        }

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
            trace.append({"stage": "3d.component_lookup", "tool": "component_library_lookup", "status": "completed", "component_count": len(components)})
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
        result = (
            InterpretationResult.model_validate(state["result"])
            if isinstance(state.get("result"), dict)
            else state["result"]
        )
        retry_count = int(state.get("retry_count", 0))
        if result.route == "configuration" and result.design is not None:
            design = result.design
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
                return {**state, "result": result, "assembly": None, "retry_count": retry_count + 1}
        if result.route == "configuration" and result.design is not None and state.get("assembly") is None:
            result = result.model_copy(update={
                "route": "clarification",
                "clarification": "A compatible 3D assembly could not be planned from the approved components.",
                "missing_fields": ["assembly_configuration"],
            })
            return {**state, "result": result, "retry_count": retry_count + 1}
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
        try:
            result = self._graph.invoke({
                "thread_id": thread_id,
                "conversation_history": conversation_history or [],
                "question": question,
                "current_design": current_design,
                "inventory": inventory,
                "materials": materials,
            }, config={"configurable": {"thread_id": thread_id}})
            if self.model is not None:
                self.last_request_succeeded = True
            return result
        except Exception as exc:
            if self.provider:
                self.last_request_error = _sanitized_provider_error(exc, self._api_key)
                logger.error(
                    "%s request failed for model=%s (%s): %s",
                    self.provider,
                    self.model_name,
                    type(exc).__name__,
                    self.last_request_error,
                )
                raise RuntimeError(
                    f"{self.provider} request failed ({type(exc).__name__}): {self.last_request_error}"
                ) from exc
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
