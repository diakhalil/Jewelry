import importlib
import os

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
planned = module.plan_assembly_tool(result["result"].design.model_dump(), [])
assert isinstance(planned, dict)
assert module.AssemblyConfiguration.model_validate(planned).ring_size == 7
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
print(result["result"].design.model_dump_json())
