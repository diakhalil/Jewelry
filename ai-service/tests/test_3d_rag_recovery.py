"""Actual shared ReAct/tool integration with scripted model responses, no API calls."""
from urllib.error import URLError
from unittest.mock import Mock

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool
from pydantic import Field

from test_3d_integration_policy import module, instance


class ScriptedModel(FakeMessagesListChatModel):
    seen: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        self.seen.append(messages)
        return super()._generate(messages, **kwargs)


def call(name, args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name}])


def agent(responses):
    item = instance()
    item.model = ScriptedModel(responses=responses)
    for attr, name, func, schema in [
        ("component_lookup_tool", "component_3d_library_lookup", module.lookup_components, module.DesignToolInput),
        ("assembly_planner_tool", "modular_3d_assembly_planner", module.plan_assembly_tool, module.AssemblyPlannerToolInput),
        ("material_mapper_tool", "material_gem_appearance_mapper", module.map_material_and_gem_appearance, module.DesignToolInput),
    ]:
        setattr(item, attr, StructuredTool.from_function(func=func, name=name, description=name,
                                                        args_schema=schema, handle_tool_error=True))
    return item


def current():
    return module.CandidateJewelryDesign(kind="ring", style="tennis", metal="rose-gold", gem="diamond",
        diamond_color="blue", stone_count=16, ring_size=7).model_dump()


def state(question, design=None):
    return {"question": question, "current_design": design, "conversation_history": [],
            "inventory": [{"gem": "diamond", "qty": 32}], "materials": [], "trace": []}


def unavailable(*args, **kwargs):
    raise RuntimeError("The RAG service is unavailable. Check RAG_SERVICE_URL and start the RAG API.") from URLError("test service unavailable")


def count_clarification():
    return call("submit_final_response", {"route": "clarification", "draft": {"stone_count": 5},
        "clarification": "This tennis geometry supports 8–32 stones. Which supported count would you like?",
        "count_options": [8, 16, 24], "missing_fields": ["stone_count"]})


@pytest.mark.parametrize("delegate", [False, True])
def test_invalid_count_clarifies_preserves_16_with_unavailable_rag(monkeypatch, delegate):
    retrieval = Mock(side_effect=unavailable)
    monkeypatch.setattr(module, "answer_with_react", retrieval)
    responses = [call("component_3d_library_lookup", {"design": {**current(), "stone_count": 5}})]
    if delegate:
        responses.append(call("consult_rag_agent", {"question": "What stone counts can this geometry support?"}))
    responses.append(count_clarification())
    item = agent(responses)
    result = item._react(state("Change the number of diamonds to 5. Keep everything else unchanged.", current()))
    output = result["result"]
    assert output.route == "clarification" and result["assembly"] is None
    assert {k: output.draft[k] for k in current()} == current()
    assert output.draft["_pending_design_changes"] == {"stone_count": 5}
    assert output.options == ["8", "16", "24"]
    assert retrieval.call_count == int(delegate)
    messages = item.model.seen[-1]
    assert any(isinstance(m, ToolMessage) and m.name == "component_3d_library_lookup" and m.status == "error" for m in messages)
    assert "not 8 <= self.stone_count <= 32" in messages[1].content
    assert len(item.model.seen) == len(responses)


def configuration_responses(design):
    components = module.lookup_components(design)
    return [
        call("component_3d_library_lookup", {"design": design}),
        call("modular_3d_assembly_planner", {"design": design, "components": components}),
        call("material_gem_appearance_mapper", {"design": design}),
        call("submit_final_response", {"route": "configuration", "design": design,
                                      "requested_gemstone_color": design["diamond_color"]}),
    ]


def test_actual_tool_recovery_to_24_retains_blue_rose_gold_and_size(monkeypatch):
    retrieval = Mock(side_effect=unavailable)
    monkeypatch.setattr(module, "answer_with_react", retrieval)
    design = {**current(), "stone_count": 24}
    item = agent(configuration_responses(design))
    previous = {**current(), "_pending_design_changes": {"stone_count": 5}}
    result = item._validate(item._react(state("Use 24 diamonds instead. Keep everything else unchanged.", previous)))
    assert result["result"].route == "configuration"
    assert result["result"].design.model_dump() == design
    assert result["assembly"] == module.plan_assembly(design, module.lookup_components(design))
    retrieval.assert_not_called()


def test_new_solitaire_actual_tools_preserve_pink_and_four_prongs(monkeypatch):
    retrieval = Mock(side_effect=unavailable)
    monkeypatch.setattr(module, "answer_with_react", retrieval)
    design = module.CandidateJewelryDesign(kind="ring", style="solitaire", metal="rose-gold", gem="diamond",
        diamond_color="pink", stone_count=1, prong_count=4, ring_size=7).model_dump()
    item = agent(configuration_responses(design))
    result = item._validate(item._react(state("Generate a rose gold solitaire with one pink diamond, four prongs, US size 7.")))
    assert result["result"].route == "configuration"
    assert result["result"].design.model_dump() == design
    assert result["assembly"].gemstone_material == module._appearance_materials(result["result"].design)[1]
    assert result["current_design"] is None
    retrieval.assert_not_called()


def test_required_retrieval_failure_clarifies_without_evidence_or_approval(monkeypatch):
    retrieval = Mock(side_effect=unavailable)
    monkeypatch.setattr(module, "answer_with_react", retrieval)
    item = agent([
        call("consult_rag_agent", {"question": "Find cited jewelry care guidance."}),
        call("consult_rag_agent", {"question": "Retry the guidance retrieval."}),
        call("submit_final_response", {"route": "clarification",
            "clarification": "The requested guide evidence is unavailable. Please try retrieval later.",
            "missing_fields": ["retrieval_evidence"]}),
    ])
    result = item._validate(item._react(state("Find cited jewelry care guidance.")))
    assert result["result"].route == "clarification" and result["assembly"] is None
    assert result["result"].sources == [] and result["validation_decision"] is None
    assert retrieval.call_count == 1
    feedback = [m for m in item.model.seen[-1] if isinstance(m, ToolMessage)]
    assert len(feedback) == 2 and all(m.status == "error" for m in feedback)
    assert all("no retrieved evidence" in m.content for m in feedback)


def test_genuine_retrieval_remains_available_and_preserves_sources(monkeypatch):
    evidence = {"answer": "Guide evidence from the retrieval test fixture.",
                "sources": [{"kind": "text", "file_name": "care-guide.pdf"}]}
    retrieval = Mock(return_value=evidence)
    monkeypatch.setattr(module, "answer_with_react", retrieval)
    item = agent([call("consult_rag_agent", {"question": "Find cited jewelry care guidance."}),
        call("submit_final_response", {"route": "knowledge", "answer": evidence["answer"]})])
    result = item._react(state("Find cited jewelry care guidance."))
    retrieval.assert_called_once()
    assert result["result"].answer == evidence["answer"]
    assert result["result"].sources == evidence["sources"]


def test_unrelated_rag_implementation_error_is_not_misreported_as_unavailability(monkeypatch):
    monkeypatch.setattr(module, "answer_with_react", Mock(side_effect=RuntimeError("Unexpected implementation error")))
    item = agent([call("consult_rag_agent", {"question": "Find cited guidance."})])
    with pytest.raises(RuntimeError, match="Unexpected implementation error"):
        item._react(state("Find cited guidance."))
