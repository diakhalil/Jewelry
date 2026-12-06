"""Customer wording for styles and sizes must resolve to the catalog's own labels."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agents.requirements_agent.intake.brief import Brief, ReviseDesignBrief, apply_update
from agents.requirements_agent.intake.catalog import Catalog, resolve_label
from agents.jewelry_3d.agent import _named_storefront_style, load_manifest

STYLES = ["Aurora Band", "Celeste Solitaire", "Tennis Horizon"]
RING = {"jewelry_type": ["ring"]}
CATALOG = Catalog(inventory={}, rules=[
    {"field": "jewelry_type", "when": {}, "options": ["ring", "necklace"]},
    {"field": "metal", "when": RING, "options": ["gold", "silver"]},
    {"field": "measurement", "when": RING, "unit": "mm", "options": ["14 mm", "14.4 mm", "22.6 mm"]},
    {"field": "style", "when": RING, "options": STYLES},
])


@pytest.mark.parametrize("text, label", [
    ("Solitaire", "Celeste Solitaire"), ("celestial", "Celeste Solitaire"),
    ("Celeste Solitaire", "Celeste Solitaire"), ("aurora", "Aurora Band"), ("tennis", "Tennis Horizon"),
    ("plain band", None), ("halo", None), ("solitaire or tennis", None),
])
def test_style_wording_resolves_only_to_one_catalog_label(text, label):
    assert resolve_label(text, STYLES) == label


def test_solitaire_reply_with_bare_diameter_is_saved_and_panel_moves_to_metal():
    # The exact arguments Gemini sent for "I meant the solitaire" after "celestial ring of diameter 14 mm".
    update = ReviseDesignBrief(replacements=[
        {"field": "jewelry_type", "value": "ring", "intent": "required"},
        {"field": "measurement", "value": "14", "unit": "mm", "intent": "required"},
        {"field": "style", "value": "Solitaire", "intent": "required"},
    ])
    brief, rejected = apply_update(Brief(), update, CATALOG, "I meant the solitaire")
    saved = {p.field: p.value for p in brief.preferences}
    assert rejected == []
    assert saved["measurement"] == "14 mm" and saved["style"] == "Celeste Solitaire"
    assert brief.pending_options == []
    assert brief.option_field == "metal" and brief.options == ["gold", "silver"]


def test_bare_number_still_needs_a_unit():
    update = ReviseDesignBrief(replacements=[
        {"field": "jewelry_type", "value": "ring", "intent": "required"},
        {"field": "measurement", "value": "14", "intent": "required"},
    ])
    brief, rejected = apply_update(Brief(), update, CATALOG, "14")
    assert [item["field"] for item in rejected] == ["measurement"]


def test_3d_agent_recognizes_celestial_in_a_full_sentence():
    manifest = load_manifest()
    assert _named_storefront_style("i want to generate a celestial ring of diameter 14 mm", manifest) == (
        "Celeste Solitaire", "solitaire")
    assert _named_storefront_style("a plain gold band with a ruby", manifest) is None


def test_ring_only_style_implies_the_ring_piece():
    catalog = Catalog(inventory={}, rules=[
        *CATALOG.rules,
        {"field": "style", "when": {"jewelry_type": ["necklace"]}, "options": ["birthstone"]},
        {"field": "style", "when": {"jewelry_type": ["bracelet"]}, "options": ["birthstone"]},
    ])
    update = ReviseDesignBrief(replacements=[{"field": "style", "value": "celestial", "intent": "required"}])
    brief, _ = apply_update(Brief(), update, catalog, "a celestial one")
    assert {p.field: p.value for p in brief.preferences}["jewelry_type"] == "ring"
    shared = ReviseDesignBrief(replacements=[{"field": "style", "value": "birthstone", "intent": "required"}])
    brief, _ = apply_update(Brief(), shared, catalog, "birthstone")
    assert brief.option_field == "jewelry_type"


def test_cut_given_before_color_waits_instead_of_being_rejected():
    catalog = Catalog.model_validate({
        "inventory": {"cuts": [
            {"value": "Princess", "when": {"color": "Traditional"}},
            {"value": "Round", "when": {"color": "Pink"}},
        ], "colors": [{"value": "Traditional"}, {"value": "Pink"}]},
        "rules": [*(rule.model_dump() for rule in CATALOG.rules),
                  {"field": "color", "when": RING, "source": "colors"},
                  {"field": "cut", "when": RING, "source": "cuts"}],
    })
    first = ReviseDesignBrief(replacements=[
        {"field": "jewelry_type", "value": "ring", "intent": "required"},
        {"field": "cut", "value": "princess cut", "intent": "required"},
    ])
    brief, rejected = apply_update(Brief(), first, catalog, "princess cut")
    assert rejected == [] and [p.value for p in brief.deferred] == ["princess cut"]
    assert "cut" not in brief.pending_options

    colored, rejected = apply_update(brief, ReviseDesignBrief(replacements=[
        {"field": "color", "value": "Traditional", "intent": "required"}]), catalog, "Traditional")
    assert rejected == [] and colored.deferred == []
    assert {p.field: p.value for p in colored.preferences}["cut"] == "Princess"

    unavailable, rejected = apply_update(brief, ReviseDesignBrief(replacements=[
        {"field": "color", "value": "Pink", "intent": "required"}]), catalog, "Pink")
    assert [r["field"] for r in rejected] == ["cut"] and unavailable.option_field == "cut"
    assert unavailable.options == ["Round"]


def test_panel_selection_filed_under_a_field_that_does_not_apply_is_saved_to_the_panel_field():
    catalog = Catalog.model_validate({
        "inventory": {"colors": [{"value": "Traditional"}, {"value": "Pink"}]},
        "rules": [*(rule.model_dump() for rule in CATALOG.rules),
                  {"field": "color", "when": RING, "source": "colors"},
                  {"field": "stone_color", "when": {"jewelry_type": ["necklace"], "style": ["birthstone"]},
                   "source": "colors"}],
    })
    shown = Brief(preferences=[{"field": "jewelry_type", "value": "ring", "intent": "required"}],
                  option_field="color", options=["Traditional", "Pink"])
    misfiled = ReviseDesignBrief(replacements=[{"field": "stone_color", "value": "Traditional", "intent": "required"}])
    brief, rejected = apply_update(shown, misfiled, catalog, "Traditional")
    assert rejected == [] and {p.field: p.value for p in brief.preferences}["color"] == "Traditional"
    # A value that is not on the panel is not reassigned.
    other = ReviseDesignBrief(replacements=[{"field": "stone_color", "value": "Purple", "intent": "required"}])
    assert [r["field"] for r in apply_update(shown, other, catalog, "Purple")[1]] == ["stone_color"]


def test_per_gem_color_limit_hides_other_stock_from_the_offered_choices():
    catalog = Catalog.model_validate({
        "inventory": {"colors": [
            {"value": "blue", "when": {"stone": "Sapphire"}}, {"value": "Yellow", "when": {"stone": "Sapphire"}},
            {"value": "Pink", "when": {"stone": "Sapphire"}}, {"value": "Yellow", "when": {"stone": "Diamond"}},
        ], "gems": [{"value": "Sapphire"}, {"value": "Diamond"}]},
        "rules": [*(rule.model_dump() for rule in CATALOG.rules),
                  {"field": "stone", "when": RING, "source": "gems"},
                  {"field": "color", "when": RING, "source": "colors",
                   "options_by_stone": {"Sapphire": ["blue", "Pink"]}}],
    })
    sapphire = {"jewelry_type": {"ring"}, "stone": {"sapphire"}}
    assert catalog.choices_for("color", sapphire) == ["blue", "Pink"]
    # Gems without a limit keep all their in-stock colors.
    assert catalog.choices_for("color", {"jewelry_type": {"ring"}, "stone": {"diamond"}}) == ["Yellow"]
    assert catalog.restricts("color", sapphire)


def test_every_catalog_field_is_accepted_by_the_requirements_schema():
    # A field the schema rejects (e.g. Aurora's stone_color_1) aborts the whole turn.
    import typing
    import httpx
    from agents.requirements_agent.brief import Facet
    from agents.requirements_agent.intake.catalog import load_catalog
    try:
        fields = {rule.field for rule in load_catalog().rules}
    except httpx.HTTPError:
        pytest.skip("backend catalog API is not running")
    assert fields <= set(typing.get_args(Facet))


def test_first_turn_color_filed_under_a_field_for_another_piece_is_refiled():
    catalog = Catalog.model_validate({
        "inventory": {"colors": [{"value": "Kentucky", "when": {"stone": "Sapphire"}}],
                      "gems": [{"value": "Sapphire"}], "birth": [{"value": "Kentucky"}]},
        "rules": [*(rule.model_dump() for rule in CATALOG.rules),
                  {"field": "stone", "when": RING, "source": "gems"},
                  {"field": "color", "when": RING, "source": "colors"},
                  {"field": "stone_color", "when": {"jewelry_type": ["necklace"]}, "source": "birth"}],
    })
    update = ReviseDesignBrief(replacements=[
        {"field": "jewelry_type", "value": "ring", "intent": "required"},
        {"field": "stone", "value": "Sapphire", "intent": "required"},
        {"field": "stone_color", "value": "Kentucky", "intent": "required"},
    ])
    brief, rejected = apply_update(Brief(), update, catalog, "a Kentucky sapphire ring")
    assert rejected == [] and {p.field: p.value for p in brief.preferences}["color"] == "Kentucky"
