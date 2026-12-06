"""Exercise the actual builder rules, LangGraph tool routing and HTTP response with an offline model."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import os
import httpx
from tempfile import TemporaryDirectory
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

SERVICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE / "src"))
from agents.requirements_agent import agent as specialist
from agents.shared.logging import agent_logging, request_log_id
from agents.requirements_agent.intake.brief import Brief, Preference, ReviseDesignBrief, apply_update
from agents.requirements_agent.intake.brief import Brief as StorefrontBrief
from agents.requirements_agent.intake.catalog import Catalog
from agents.requirements_agent.intake.tools import lookup


def choice(field, value, **kwargs):
    return Preference(field=field, value=value, intent=kwargs.pop("intent", "required"), **kwargs)


def call(name, **args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": str(uuid4())}])


class ToolModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class RequirementsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rules = subprocess.check_output(["node", "-e",
            "console.log(JSON.stringify(require('./scripts/seedDesignCatalog').builderRules()))"],
            cwd=SERVICE.parent / "BackEnd", text=True)
        cls.catalog = Catalog(rules=json.loads(rules), inventory={
            "metals": [{"value": "silver"}, {"value": "gold"}],
            "ring_gems": [{"value": "Ruby"}, {"value": "Lab-grown Pink"}],
            "ring_cuts": [{"value": "oval", "when": {"stone": "Ruby"}}],
            "months": [{"value": "February"}, {"value": "March"}],
            "birth_colors": [{"value": "Violet", "when": {"birth_month": "February"}},
                             {"value": "Blue", "when": {"birth_month": "March"}}],
            "birth_cuts": [{"value": "round", "when": {"birth_month": "February", "stone_color": "Violet"}},
                           {"value": "oval", "when": {"birth_month": "March", "stone_color": "Blue"}}],
            "charm_colors": [{"value": "Gold"}],
            "charms": [{"value": "letter cursive · A001", "when": {"charm_color": "Gold"},
                        "attributes": {"charm_kind": "letter"}}],
        })

    def revise(self, *prefs, base=None, message="", **args):
        return apply_update(base or Brief(), ReviseDesignBrief(replacements=list(prefs), **args), self.catalog, message)[0]

    def test_numeric_tool_input_can_supply_amount_and_unit_once(self):
        measurement = Preference.model_validate({"field": "measurement", "amount": 17.3, "unit": "mm", "intent": "required"})
        self.assertEqual(measurement.value, "17.3 mm")
        ring = self.revise(choice("jewelry_type", "ring"), measurement)
        self.assertNotIn("measurement", ring.missing)

    def test_numeric_lookup_and_revision_agree_with_the_visible_ring_options(self):
        for style, field, text, expected in [
            ("Aurora Band", "stone_count", "3 stones", "3"),
            ("Aurora Band", "stone_count", 3, "3"),
            ("Aurora Band", "stone_count", "4 stones", None),
            ("Celeste Solitaire", "stone_count", "3 stones", None),
            ("Aurora Band", "measurement", "14 mm diameter", "14 mm"),
            ("Aurora Band", "measurement", "14 millimetres", "14 mm"),
            ("Aurora Band", "measurement", "1.4 cm", "14 mm"),
            ("Aurora Band", "measurement", "14.1 mm", None),
            ("Aurora Band", "measurement", "US 14", None),
        ]:
            with self.subTest(style=style, text=text):
                ring = self.revise(choice("jewelry_type", "ring"), choice("style", style))
                panel, result = lookup(ring, {"field": field, "search": text}, self.catalog, "")
                self.assertEqual(result["options"], panel.options)
                self.assertEqual(result["matching_values"], [expected] if expected else [])
                updated = self.revise(choice(field, text), base=ring)
                saved = [p for p in updated.preferences if p.field == field]
                self.assertEqual([p.value for p in saved], result["matching_values"])
                if expected:
                    self.assertIn(expected, panel.options)
                    self.assertNotIn(field, updated.missing)
                    if field == "measurement":
                        self.assertEqual((saved[0].amount, saved[0].unit), (14, "mm"))
                else:
                    self.assertIn(field, updated.pending_options)

    def test_ring_dependencies_and_revisions(self):
        ring = self.revise(choice("style", "Celeste Solitaire"), choice("jewelry_type", "ring"),
            choice("metal", "silver"), choice("measurement", "diameter", amount=1.73, unit="cm"))
        self.assertEqual((ring.option_field, ring.options), ("stone_count", ["0", "1", "2"]))
        ring = self.revise(choice("stone_count", "2"), choice("stone", "ruby"), base=ring)
        self.assertEqual(ring.missing, ["side_stone_1", "cut"])
        ring = self.revise(choice("side_stone_1", "Lab-grown Pink"), choice("cut", "oval"), base=ring)
        self.assertEqual(ring.status, "ready")
        for change in [choice("stone_count", "0"), choice("style", "Tennis Horizon")]:
            revised = self.revise(change, base=ring)
            self.assertEqual(revised.status, "ready")
            self.assertFalse({"cut", "side_stone_1"}.intersection(p.field for p in revised.preferences))

    def test_rejected_revisions_preserve_valid_choices_until_resolved(self):
        ring = self.revise(choice("jewelry_type", "ring"), choice("style", "Aurora Band"), choice("metal", "silver"))
        rejected = self.revise(choice("style", "halo"), choice("metal", "platinum"), base=ring, clear_fields=["style"])
        self.assertEqual(rejected.preferences, ring.preferences)
        self.assertCountEqual(rejected.pending_options, ["style", "metal"])
        corrected = self.revise(choice("metal", "gold"), base=rejected)
        self.assertEqual(corrected.pending_options, ["style"])
        self.assertEqual(corrected.options, ["Aurora Band", "Celeste Solitaire", "Tennis Horizon"])

    def test_style_switch_preserves_common_choices_and_queries_do_not_edit(self):
        for kind, length in [("necklace", 14), ("bracelet", 7)]:
            name = self.revise(choice("jewelry_type", kind), choice("style", "name"), choice("metal", "Silver"),
                choice("measurement", "length", amount=length, unit="in"), choice("chain", "Cable"),
                choice("personalization", "Hala"), choice("lettering_style", "Bubble"))
            self.assertEqual(name.status, "ready")
            browse, _ = lookup(name, {"field": "birth_month", "context": [{"field": "style", "value": "birthstone"}]},
                               self.catalog, "")
            self.assertEqual(browse.preferences, name.preferences)
            self.assertEqual(browse.options, ["February", "March"])
            birth = self.revise(choice("style", "birthstone"), choice("birth_month", "February"), base=name)
            self.assertEqual(birth.missing, ["stone_color", "cut"])
            self.assertEqual(birth.options, ["Violet"])
            self.assertFalse({"personalization", "lettering_style"}.intersection(p.field for p in birth.preferences))
            done = self.revise(choice("stone_color", "Violet"), choice("cut", "round"), base=birth)
            self.assertEqual(done.status, "ready")
            march = self.revise(choice("birth_month", "March"), base=done)
            self.assertEqual(march.options, ["Blue"])
            self.assertEqual(march.missing, ["stone_color", "cut"])

    def test_letter_charm_requires_text_and_earrings_require_shape(self):
        earrings = self.revise(choice("jewelry_type", "earrings"), choice("style", "charm"), choice("metal", "Gold"),
            choice("charm_color", "Gold"), choice("charm", "letter cursive · A001"))
        self.assertCountEqual(earrings.missing, ["earring_shape", "charm_text"])
        self.assertEqual(self.revise(choice("charm_text", "Hala"), choice("earring_shape", "Dangling"),
                                    base=earrings).status, "ready")
        bad = self.revise(choice("charm", "heart"), base=earrings)
        self.assertEqual(bad.pending_options, ["charm"])
        birth = self.revise(choice("style", "birthstone"), base=earrings)
        self.assertIn("backing", birth.missing)
        self.assertNotIn("charm_text", birth.missing)

    def test_delegations_extras_conflicts_and_new_design(self):
        brief = self.revise(choice("jewelry_type", "necklace"),
            choice("chain", "designer choice", intent="delegated", delegation_quote="choose the chain"),
            choice("measurement", "designer choice", intent="delegated"), choice("other", "Matching gift box"),
            message="You can choose the chain")
        self.assertIn("measurement", brief.pending_options)
        self.assertNotIn("chain", brief.missing)
        self.assertIn("other", brief.review_reasons)
        brief = self.revise(choice("budget_min", "200 USD", amount=200, unit="USD"),
                            choice("budget_max", "100 USD", amount=100, unit="USD"), base=brief)
        self.assertIn("budget_max", brief.validation_issues)
        self.assertFalse(self.revise(base=brief, clear_fields=["budget_min"]).validation_issues)
        separate = self.revise(choice("jewelry_type", "earrings"), new_design=True, base=brief)
        self.assertEqual([p.field for p in separate.preferences], ["jewelry_type"])
        ambiguous = self.revise(choice("style", "charm"), choice("style", "birthstone"), base=separate)
        self.assertEqual(ambiguous.pending_options, ["style"])
        self.assertNotIn("style", [p.field for p in ambiguous.preferences])

    def test_react_tools_write_request_scoped_events_and_preserve_turn_order(self):
        changes = [choice("jewelry_type", "ring"), choice("style", "Aurora Band"),
                   choice("measurement", "14 mm"), choice("stone_count", "3 stones"),
                   choice("occasion", "private-customer-occasion")]
        decision = call("ReviseDesignBrief", replacements=[p.model_dump() for p in changes])
        decision.tool_calls += call("LookupSupportedOptions", field="stone_count").tool_calls
        answer = "Which stone would you like in the center?"
        model = ToolModel(responses=[decision, AIMessage(content=answer)])
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"AGENT_LOG_PATH": str(Path(directory) / "agents.log")}):
            token = request_log_id.set("intake-test")
            try:
                with agent_logging() as path, patch.object(specialist, "load_catalog", return_value=self.catalog):
                    result = specialist.update_requirements("private-customer-message", None, [], model)
                log = path.read_text(encoding="utf-8")
            finally:
                request_log_id.reset(token)
        self.assertEqual(result["answer"], answer)
        self.assertEqual(result["brief"]["options"], ["0", "1", "2", "3"])
        self.assertNotIn("measurement", result["brief"]["missing"])
        self.assertIn("side_stone_2", result["brief"]["missing"])
        for event in ("agent.started", "model.started", "tool.started", "requirements.brief.completed"):
            self.assertIn(f"event={event}", log)
        self.assertIn("agent=requirements", log)
        self.assertNotIn("request=", log)
        self.assertNotIn("run_id=", log)
        self.assertNotIn("private-customer", log)

    def test_missing_currency_and_missing_diameter_remain_open(self):
        changes = [choice("budget_max", "$10", amount=10, unit="USD"), choice("jewelry_type", "ring")]
        brief = self.revise(*changes, message="I want a ring under $10")
        self.assertIsNone(next(p.unit for p in brief.preferences if p.field == "budget_max"))
        self.assertIn("budget_max", brief.validation_issues)
        self.assertIn("measurement", brief.missing)

    def test_catalog_failure_and_empty_model_response(self):
        reply = "I couldn't check the store catalog."
        model = ToolModel(responses=[call("ReviseDesignBrief", replacements=[choice("metal", "Gold").model_dump()]),
                                     AIMessage(content=reply)])
        with patch.object(specialist, "load_catalog", side_effect=httpx.ConnectError("offline")):
            result = specialist.update_requirements("Make it gold", None, [], model)
        self.assertIn("haven't changed or completed", result["answer"])
        self.assertFalse(result["brief"]["preferences"])
        self.assertEqual(result["brief"]["status"], "collecting")
        with self.assertRaisesRegex(RuntimeError, "empty final update"):
            specialist.update_requirements("Hello", None, [], ToolModel(responses=[AIMessage(content="")]))

    def test_model_cannot_claim_a_collecting_brief_is_complete(self):
        draft = StorefrontBrief(status="collecting")
        reply = specialist._keep_reply_consistent_with_brief(
            "Got it, your design brief is all set!", draft,
        )
        self.assertIn("still in progress", reply)
