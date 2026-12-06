"""The options panel and the reply's question must always be about the same field."""
import sys
from pathlib import Path
from uuid import uuid4

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agents.requirements_agent import agent as specialist
from agents.requirements_agent.intake.catalog import Catalog

RING = {"jewelry_type": ["ring"]}


def catalog():
    return Catalog.model_validate({
        "inventory": {"metals": [{"value": "gold"}, {"value": "silver"}]},
        "rules": [
            {"field": "jewelry_type", "when": {}, "options": ["ring", "necklace"]},
            {"field": "metal", "when": RING, "source": "metals"},
            {"field": "measurement", "when": RING, "unit": "mm", "options": ["14 mm", "14.4 mm"]},
            {"field": "style", "when": RING, "options": ["Celeste Solitaire", "Tennis Horizon"]},
        ],
    })


class Scripted(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def call(name, **args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": str(uuid4())}])


def run(monkeypatch, replacements, reply, option_field):
    monkeypatch.setattr(specialist, "load_catalog", catalog)
    monkeypatch.setattr(specialist, "query_supported_options", lambda model, **kw: {
        "field": kw["field"], "options": ["gold", "silver"], "tables": ["material"]})
    model = Scripted(responses=[
        call("ReviseDesignBrief", replacements=replacements),
        call("submit_final_response", reply=reply, option_field=option_field),
    ])
    return specialist.update_requirements("I want a celeste ring", None, [], model)


RING_ONLY = [{"field": "jewelry_type", "value": "ring", "intent": "required"},
             {"field": "style", "value": "celeste", "intent": "required"}]


def test_question_about_a_field_that_is_not_open_is_replaced(monkeypatch):
    # The screenshot case: reply asks for a color while the brief still needs other choices.
    out = run(monkeypatch, RING_ONLY, "Lovely! What gemstone color would you like for your Sapphire?", "color")
    assert out["brief"]["option_field"] == "metal"
    assert out["brief"]["options"] == ["gold", "silver"]
    assert out["answer"] == "Lovely! Which metal would you like? Please choose from the options below."


def test_panel_follows_the_open_field_the_reply_asks_about(monkeypatch):
    out = run(monkeypatch, RING_ONLY, "What inner diameter would you like?", "measurement")
    assert out["brief"]["option_field"] == "measurement"
    assert out["brief"]["options"] == ["14 mm", "14.4 mm"]
    assert out["answer"] == "What inner diameter would you like?"


def test_matching_reply_and_panel_are_left_unchanged(monkeypatch):
    out = run(monkeypatch, RING_ONLY, "Which metal would you like?", "metal")
    assert out["brief"]["option_field"] == "metal"
    assert out["answer"] == "Which metal would you like?"
