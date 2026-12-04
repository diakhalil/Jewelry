import importlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from src.agents.supervisor.supervisor import SupervisorDecision

os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("OLLAMA_MODEL", None)

module = importlib.import_module("src.agents.jewelry_3d.agent")
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("GOOGLE_API_KEY", None)
os.environ.pop("OLLAMA_MODEL", None)
agent = module.ConfigurationAgent()
graph = agent._graph.get_graph()
assert set(graph.nodes) == {
    "__start__", "input_guard", "supervisor", "jewelry_3d_agent", "rag_agent",
    "database_agent", "requirements_agent", "validation", "output_guard", "__end__",
}
assert {edge.target for edge in graph.edges if edge.source == "supervisor"} == {
    "jewelry_3d_agent", "rag_agent", "database_agent", "requirements_agent", "validation", "output_guard",
}
assert {edge.target for edge in graph.edges if edge.source == "input_guard"} == {"supervisor", "output_guard"}
assert {edge.target for edge in graph.edges if edge.source == "output_guard"} == {"__end__"}
assert {edge.target for edge in graph.edges if edge.source == "__start__"} == {"input_guard"}

inventory = [
    {"gem": "Diamond", "cut": "round", "color": "clear", "qty": 157, "stoneID": "S001"},
    {"gem": "Sapphire", "cut": "round", "color": "blue", "qty": 91, "stoneID": "S013"},
    {"gem": "Emerald", "cut": "oval", "color": "green", "qty": 109, "stoneID": "S006"},
]
materials = [
    {"materialID": "MT01", "metal": "14K Gold", "price": 12},
    {"materialID": "MT02", "metal": "gold", "price": 15},
    {"materialID": "MT05", "metal": "rose gold", "price": 13},
]

result = agent.invoke(
    "Create a rose gold emerald ring",
    None,
    inventory,
    materials,
)

assert result["result"].route == "configuration"
assert result["result"].design.kind == "ring"
assert result["result"].design.metal == "rose-gold"
assert result["result"].design.gem == "emerald"
assert result["assembly"] is not None
assert any(trace["tool"] == "live_inventory_semantic_match" for trace in result["trace"])
assert next(event["next"] for event in result["trace"] if "next" in event) == "jewelry_3d_agent"
assert agent._validate(result)["result"].route == "configuration"

with patch.object(module, "retrieve_and_answer", return_value={
    "answer": "Measure your finger with a ring sizer. [T1]",
    "sources": [{"label": "T1", "kind": "text", "file_name": "Ring Size Guide.pdf"}],
    "response_mode": "text",
    "retrieval": {},
}):
    knowledge = agent.invoke("How do I measure my ring size?", None, inventory, materials)
assert knowledge["result"].route == "knowledge"
assert knowledge["result"].answer == "Measure your finger with a ring sizer. [T1]"
assert knowledge["assembly"] is None
assert [event["next"] for event in knowledge["trace"] if "next" in event] == ["rag_agent", "validation"]
assert any(event["stage"] == "rag.agent" for event in knowledge["trace"])

unrelated = agent.invoke("Show me the event schedule", None, inventory, materials)
assert unrelated["result"].route == "clarification"
assert [event["next"] for event in unrelated["trace"] if "next" in event] == ["end"]

without_emerald = [stone for stone in inventory if stone["gem"] != "Emerald"]
out_of_stock = agent.invoke("Create a rose gold emerald ring", None, without_emerald, materials)
assert out_of_stock["result"].route == "clarification"
assert out_of_stock["assembly"] is None

design = result["result"].design.model_dump()
components = module.lookup_components(design)
planned = module.plan_assembly_tool(design, components)
assert isinstance(planned, dict)
assert module.AssemblyConfiguration.model_validate(planned).ring_size == 7
assert {item["component_id"] for item in planned["transforms"]} == {item["component_id"] for item in components}
manifest = module.load_manifest()
band = next(component for component in manifest["components"] if component["role"] == "band" and "ring" in component["supported_kinds"])
band["component_id"] = "TEST-RING-BAND"
with patch.object(module, "load_manifest", return_value=manifest):
    revised = module.plan_assembly_tool(design, module.lookup_components(design))
assert revised["transforms"][0]["component_id"] == "TEST-RING-BAND"
try:
    module.plan_assembly_tool(design, [])
except ValueError as error:
    assert "Missing approved components" in str(error)
else:
    raise AssertionError("The agent generated an assembly without approved components")
for unsupported_values in (
    {"gemstone_shape": "oval"},
    {"gemstone_size_mm": 6.0},
    {"band_width_mm": 2.5},
    {"band_thickness_mm": 2.0},
    {"prong_count": 6},
):
    unsupported = result["result"].model_copy(update={
        "design": result["result"].design.model_copy(update=unsupported_values),
    })
    validated = agent._validate({**result, "result": unsupported})
    assert validated["result"].route == "clarification"
    assert validated["assembly"] is None

agent.provider = "gemini"
agent.model = Mock()
agent.model.with_structured_output.side_effect = ConnectionError("test provider unavailable")
fallback = agent.invoke("Create a rose gold emerald ring", None, inventory, materials)
assert fallback["result"].design.gem == "emerald"
assert agent.provider_status["connection"] == "failed"
assert any(trace["tool"] == "live_inventory_semantic_match" for trace in fallback["trace"])


class ScriptedToolModel(FakeMessagesListChatModel):
    decision: module.InterpretationResult

    def bind_tools(self, tools, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        result = SupervisorDecision(route="jewelry_design") if schema is SupervisorDecision else self.decision
        return RunnableLambda(lambda _: result)


configured = module.ConfigurationAgent()
configured.provider = "gemini"
configured.model = ScriptedToolModel(
    decision=module.InterpretationResult(route="configuration", design=result["result"].design),
    responses=[
        AIMessage(content="", tool_calls=[
            {"name": "component_3d_library_lookup", "args": {"design": design}, "id": "lookup"},
            {"name": "modular_3d_assembly_planner", "args": {"design": design, "components": components}, "id": "plan"},
            {"name": "material_gem_appearance_mapper", "args": {"design": design}, "id": "materials"},
        ]),
        AIMessage(content=module.InterpretationResult(route="configuration", design=result["result"].design).model_dump_json()),
    ],
)
react = configured.invoke("Make a rose gold emerald ring", None, inventory, materials)
assert next(event["next"] for event in react["trace"] if "next" in event) == "jewelry_3d_agent"
assert react["result"].route == "configuration"
assert module.AssemblyConfiguration.model_validate(react["assembly"]).gemstone_material.name == "Emerald"
assert {entry["tool"] for entry in react["trace"] if entry["stage"] == "3d.react_tool_result"} == {
    "component_3d_library_lookup", "modular_3d_assembly_planner", "material_gem_appearance_mapper",
}

configured.model = ScriptedToolModel(
    decision=module.InterpretationResult(route="clarification", clarification="Which size should I use?"),
    responses=[AIMessage(content=module.InterpretationResult(route="clarification", clarification="Which size should I use?").model_dump_json())],
)
clarification = configured.invoke("Make a ring", None, inventory, materials)
assert next(event["next"] for event in clarification["trace"] if "next" in event) == "jewelry_3d_agent"
assert clarification["result"].route == "clarification"
assert clarification["assembly"] is None
assert configured.provider_status["connection"] == "verified"

request_id = "6711f5ec-9fc4-4354-89ac-ccdeb52d7176"
with TemporaryDirectory() as directory:
    log_path = Path(directory) / "shecraft-3d.log"
    with patch.dict(os.environ, {"THREE_D_LOG_PATH": str(log_path), "THREE_D_LOCAL_ONLY": "1"}):
        with TestClient(module.app) as client:
            response = client.post(
                "/v1/3d/configure",
                headers={"X-Request-ID": request_id},
                json={"question": "Design a rose gold emerald ring", "inventory": inventory, "materials": materials},
            )
    assert response.status_code == 200
    assert response.json()["route"] == "configuration"
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert " | INFO | shecraft.agent.3d | LangGraph ready | " in lines[0]
    for event in ("Supervisor route", "Component lookup complete", "Assembly planner complete",
                  "Material mapper complete", "Validation complete"):
        assert any(f" | INFO | shecraft.agent.3d | {event} | request={request_id}" in line for line in lines)

print(result["result"].design.model_dump_json())
