"""Offline compatibility entry point for the shared LLM-driven 3D workflow.

The production local fallback was removed. A scripted model supplies decisions while
these checks execute the actual graph, typed tools, planner, and schema validation.
"""

from uuid import uuid4
from unittest.mock import Mock, patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from pydantic import ValidationError

from src.agents.jewelry_3d import agent as module
from src.agents.supervisor.supervisor import SupervisorDecision


class ScriptedModel(FakeMessagesListChatModel):
    decision: module.InterpretationResult

    def bind_tools(self, tools, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        decision = SupervisorDecision(route="jewelry_design") if schema is SupervisorDecision else self.decision
        return RunnableLambda(lambda _: decision)


design = module.CandidateJewelryDesign(kind="ring", style="solitaire", metal="rose-gold", gem="sapphire", ring_size=8, stone_count=1)
components = module.lookup_components(design.model_dump())
agent = module.ConfigurationAgent()
agent.model = ScriptedModel(
    decision=module.InterpretationResult(route="configuration", design=design),
    responses=[AIMessage(content="", tool_calls=[
        {"name": "component_3d_library_lookup", "args": {"design": design.model_dump()}, "id": "lookup"},
        {"name": "modular_3d_assembly_planner", "args": {"design": design.model_dump(), "components": components}, "id": "plan"},
        {"name": "material_gem_appearance_mapper", "args": {"design": design.model_dump()}, "id": "appearance"},
    ]), AIMessage(content=module.InterpretationResult(route="configuration", design=design).model_dump_json())],
)
result = agent.invoke("Generate a rose gold sapphire solitaire ring in US size 8.", None,
                      [{"gem": "sapphire", "qty": 1}], [], thread_id=str(uuid4()))
assert result["result"].route == "configuration"
assert module.AssemblyConfiguration.model_validate(result["assembly"]).ring_size == 8
assert {item["tool"] for item in result["trace"] if item["stage"] == "3d.react_tool_result"} == {
    "component_3d_library_lookup", "modular_3d_assembly_planner", "material_gem_appearance_mapper",
}

clarification = module.InterpretationResult.model_validate({
    "route": "clarification", "design": {"kind": "ring", "ring_size": 54, "gemstone_shape": "oval"},
    "clarification": "Which sizing system do you use?",
})
assert clarification.design is None and clarification.draft["ring_size"] == 54
for invalid in ({"ring_size": 54}, {"band_width_mm": -2}, {"gem": "diamond", "diamond_color": None}):
    try:
        module.CandidateJewelryDesign.model_validate({**design.model_dump(), **invalid})
    except ValidationError:
        pass
    else:
        raise AssertionError("Invalid configuration was accepted")

saved = {"preferences": [{"field": "metal", "value": "Titanium", "intent": "required"}]}
agent.model = Mock()

class ProviderOutage(Exception):
    code = 503

agent.model.with_structured_output.return_value.with_config.return_value.invoke.side_effect = ProviderOutage()
thread = str(uuid4())
with patch("src.agents.shared.provider.time.sleep"):
    try:
        agent.invoke("Keep my preferences", None, [], [], thread_id=thread, requirements_brief=saved)
    except module.LLMUnavailableError:
        pass
    else:
        raise AssertionError("Provider failure was presented as success")
assert agent._graph.get_state({"configurable": {"thread_id": thread}}).values["requirements_brief"] == saved
assert agent.model.with_structured_output.return_value.with_config.return_value.invoke.call_count == 3
print("PASS shared graph, real typed tools, assembly validation, clarification drafts, invalid geometry, bounded retries, checkpoint recovery")
