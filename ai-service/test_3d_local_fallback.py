import importlib
import os
from unittest.mock import Mock, patch

os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("OLLAMA_MODEL", None)

module = importlib.import_module("src.agents.chatbot")
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("GOOGLE_API_KEY", None)
os.environ.pop("OLLAMA_MODEL", None)
agent = module.ConfigurationAgent()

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
assert agent._validate(result)["result"].route == "configuration"

knowledge = agent.invoke("How do I measure my ring size?", None, inventory, materials)
assert knowledge["result"].route == "knowledge"
assert knowledge["assembly"] is None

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
print(result["result"].design.model_dump_json())
