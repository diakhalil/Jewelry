"""Tests for deterministic Requirements Brief to Validation Agent adaptation."""

from __future__ import annotations

import unittest
from uuid import UUID

from src.agents.brief import Brief, Preference
from src.validation.brief_adapter import adapt_brief_to_validation_request


def pref(field, value, intent="required", *, amount=None, unit=None, delegation_quote=None):
    return Preference(
        field=field,
        value=value,
        intent=intent,
        amount=amount,
        unit=unit,
        delegation_quote=delegation_quote,
    )


def codes(result):
    return {item["code"] for item in result.clarifications}


class BriefAdapterTests(unittest.TestCase):
    def test_maps_explicit_metal_and_gem_attributes_and_preserves_provenance(self):
        brief = Brief(preferences=[
            pref("jewelry_type", "ring"),
            pref("metal", "14K Gold"),
            pref("stone", "Diamond"),
            pref("stone_color", "Pink", "preferred"),
            pref("cut", "Oval"),
        ])

        result = adapt_brief_to_validation_request(brief, UUID("86d6d632-e20e-45d2-8504-185cbccaf48c"))

        self.assertEqual(result.request.session_id, "86d6d632-e20e-45d2-8504-185cbccaf48c")
        self.assertEqual(result.catalog_preferences, {
            "material": "14K Gold",
            "stones": [{"gem": "Diamond", "color": "Pink", "cut": "Oval"}],
        })
        self.assertEqual(result.request.catalog_preferences, result.catalog_preferences)
        self.assertEqual(result.preference_provenance[2]["source"], "requirements_brief.preferences[2]")
        self.assertEqual(result.preference_provenance[3]["intent"], "preferred")
        self.assertEqual(result.request.customer_preferences["requirements_brief"]["preferences"][2]["value"], "Diamond")
        self.assertIsNone(result.request.price_request)
        self.assertIsNone(result.request.three_d_configuration)
        self.assertFalse(result.ready_for_complete_validation)

    def test_maps_charm_design_and_color_without_making_up_quantity(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("style", "charm"), pref("charm", "heart"), pref("charm_color", "Silver")]),
            "conv-charms",
        )

        self.assertEqual(result.catalog_preferences, {"charms": [{"design": "heart", "color": "Silver"}]})
        self.assertNotIn("quantity", result.catalog_preferences["charms"][0])
        self.assertIsNone(result.request.inventory_request.get("charms"))
        self.assertIn("confirmed_component_ids_and_quantities_required", codes(result))

    def test_missing_fields_are_structured_and_do_not_block_safe_catalog_query(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("metal", "Silver")], missing=["jewelry_type", "style"]),
            "conv-missing",
        )

        self.assertTrue(result.ready_for_focused_catalog_check)
        self.assertEqual(result.status, "focused_catalog_only")
        missing = [item for item in result.clarifications if item["code"] == "brief_field_missing"]
        self.assertEqual({item["fields"][0] for item in missing}, {"brief.jewelry_type", "brief.style"})
        self.assertFalse(result.ready_for_complete_validation)

    def test_conflicting_metal_preferences_are_not_sent_to_catalog(self):
        brief = Brief(preferences=[pref("metal", "Silver"), pref("metal", "Gold")])

        result = adapt_brief_to_validation_request(brief, "conv-conflict")

        self.assertIsNone(result.catalog_preferences)
        self.assertEqual(result.status, "clarification_required")
        self.assertIn("conflicting_brief_preferences", codes(result))
        self.assertIn("no_supported_catalog_query", codes(result))

    def test_brief_level_conflicts_are_preserved_as_clarifications(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("metal", "Gold")], conflicts=["Choose one of the two styles."]),
            "conv-conflicts",
        )

        self.assertIn("brief_conflict", codes(result))
        conflict = next(item for item in result.clarifications if item["code"] == "brief_conflict")
        self.assertIn("two styles", conflict["message"])

    def test_styles_are_preserved_but_not_mapped_to_product_or_3d_style(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("jewelry_type", "ring"), pref("style", "Tennis Horizon")]),
            "conv-style",
        )

        self.assertIn("jewelry_style_mapping_unavailable", codes(result))
        self.assertIsNone(result.request.proposed_design)
        self.assertIsNone(result.request.price_request)
        self.assertIsNone(result.request.three_d_configuration)

    def test_lab_grown_color_does_not_invent_gem_species_or_select_candidate(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("stone", "Lab-grown Pink")]),
            "conv-lab",
        )

        query = result.catalog_preferences["stones"][0]
        self.assertEqual(query, {"purity": "lab grown", "color": "Pink"})
        self.assertNotIn("gem", query)
        self.assertIn("gemstone_identity_ambiguous", codes(result))
        self.assertIsNone(result.request.three_d_confirmed_components)

    def test_birth_month_is_not_guessed_as_a_gemstone(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("style", "birthstone"), pref("birth_month", "February"),
                               pref("stone_color", "Purple"), pref("cut", "Round")]),
            "conv-birthstone",
        )

        self.assertIn("birth_month_catalog_mapping_unavailable", codes(result))
        self.assertNotIn("stones", result.catalog_preferences or {})

    def test_budget_currency_is_preserved_but_numeric_comparison_is_disabled(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("budget_max", "USD 120", amount=120, unit="USD")]),
            "conv-budget",
        )

        preserved = result.request.customer_preferences["requirements_brief"]["preferences"][0]
        self.assertEqual((preserved["amount"], preserved["unit"]), (120, "USD"))
        self.assertIsNone(result.request.budget)
        self.assertIsNone(result.request.price_request)
        self.assertIn("budget_currency_compatibility_unestablished", codes(result))

    def test_us_ring_size_is_never_recast_as_inner_diameter_or_generator_size(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("jewelry_type", "ring"), pref("measurement", "US size 7")]),
            "conv-us-size",
        )

        self.assertIn("measurement_mapping_unavailable", codes(result))
        self.assertIsNone(result.request.three_d_configuration)
        self.assertEqual(result.request.customer_preferences["requirements_brief"]["preferences"][1]["value"], "US size 7")

    def test_ring_diameter_is_not_converted_into_us_ring_size(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("jewelry_type", "ring"),
                               pref("measurement", "17.3 mm inner diameter", amount=17.3, unit="mm")]),
            "conv-diameter",
        )

        self.assertIn("measurement_mapping_unavailable", codes(result))
        self.assertIsNone(result.request.three_d_configuration)

    def test_bracelet_length_is_not_converted_to_generator_diameter(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("jewelry_type", "bracelet"),
                               pref("measurement", "7 inches", amount=7, unit="in")]),
            "conv-bracelet-length",
        )

        clarification = next(item for item in result.clarifications if item["code"] == "measurement_mapping_unavailable")
        self.assertIn("bracelet length", clarification["message"])
        self.assertNotIn("diameter", result.request.customer_preferences)

    def test_stone_count_is_not_used_as_inventory_quantity_or_component_id(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("jewelry_type", "ring"), pref("stone_count", "3"), pref("stone", "Ruby")]),
            "conv-quantity",
        )

        self.assertEqual(result.catalog_preferences["stones"], [{"gem": "Ruby"}])
        self.assertNotIn("quantity", result.catalog_preferences["stones"][0])
        self.assertIsNone(result.request.inventory_request.get("material_id"))
        self.assertIsNone(result.request.price_request)
        self.assertIn("confirmed_component_ids_and_quantities_required", codes(result))

    def test_earring_shape_is_not_silently_mapped_to_database_design(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("earring_shape", "heart")]),
            "conv-earring-shape",
        )

        self.assertIn("earring_shape_catalog_mapping_unavailable", codes(result))
        self.assertIsNone(result.catalog_preferences)

    def test_delegated_or_excluded_preferences_are_not_resolved_as_choices(self):
        result = adapt_brief_to_validation_request(
            Brief(preferences=[pref("metal", "Gold", "delegated", delegation_quote="you choose"),
                               pref("stone", "Pearl", "excluded")]),
            "conv-intent",
        )

        self.assertIsNone(result.catalog_preferences)
        self.assertEqual(len(result.preference_provenance), 2)
        self.assertFalse(result.preference_provenance[0]["explicitly_stated"])
        self.assertEqual(result.preference_provenance[0]["delegation_quote"], "you choose")

    def test_every_result_explicitly_disables_complete_validation(self):
        for brief in (Brief(), Brief(preferences=[pref("metal", "Gold")])):
            with self.subTest(brief=brief.model_dump(mode="json")):
                result = adapt_brief_to_validation_request(brief, "conv-no-approval")
                self.assertFalse(result.ready_for_complete_validation)
                self.assertIs(result.ready_for_complete_validation, False)
                self.assertIsNone(result.request.price_request)
                self.assertIsNone(result.request.three_d_configuration)


if __name__ == "__main__":
    unittest.main()
