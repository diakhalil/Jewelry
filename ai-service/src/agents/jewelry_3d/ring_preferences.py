"""Resolve customer choices for a ring against the live materials and manifest."""

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from .ring_sizing import RingSize, resolve_ring_size, saved_ring


RingField = Literal["metal", "style", "gem", "ring_size"]
RING_DESIGN_FIELDS: tuple[RingField, ...] = ("metal", "style", "gem")
RING_FIELDS: tuple[RingField, ...] = (*RING_DESIGN_FIELDS, "ring_size")
_METAL_ALIASES = {"yellow gold": "gold", "sterling silver": "silver", "white gold": "white-gold", "platinum": "platinum"}
_STYLE_ALIASES = {"unadorned": "plain", "eternity": "tennis", **{
    f"{prefix} {stone}": "plain" for prefix in ("no", "without", "without a", "without any")
    for stone in ("stone", "stones", "gem", "gems", "gemstone", "gemstones")
}}
_EXCLUDED = re.compile(
    r"\b(?:instead of|anything but|(?:do not|don['’]t|not)(?:\s+(?:use|want|choose|pick|make it))?)\s+(?:a\s+)?$",
    re.I,
)
_CHANGE_METAL = re.compile(r"\b(?:change|switch|update|replace)\b.{0,40}\b(?:metal|(?:band|ring) colou?r)\b")


class RingChoices(BaseModel):
    metal: str | None = None
    style: str | None = None
    gem: str | None = None
    ring_size: RingSize | None = None
    options: dict[RingField, list[str]] = Field(default_factory=dict)


def _normalize(text: str) -> str:
    return " ".join(text.casefold().replace("-", " ").strip(".! ").split())


def is_ring_choice_reply(question: str, current: dict[str, Any]) -> bool:
    options = current.get("pending_ring_options")
    return isinstance(options, list) and _normalize(question) in {_normalize(option) for option in options if isinstance(option, str)}


def _select(question: str, labels: dict[str, str], saved: str | None = None) -> str | None:
    if not labels:
        return saved
    names = "|".join(re.escape(label) for label in sorted(labels, key=len, reverse=True))
    matches = list(re.finditer(rf"\b(?:{names})\b", question))
    if not matches:
        return saved
    selected = {labels[match[0]] for match in matches if not _EXCLUDED.search(question[:match.start()])}
    return next(iter(selected)) if len(selected) == 1 else None


def resolve_ring_choices(
    question: str, current: dict[str, Any], manifest: dict[str, Any],
    materials: list[dict[str, Any]], inventory: list[dict[str, Any]],
) -> RingChoices:
    previous = saved_ring(question, current)
    text = _normalize(question)
    bands = [entry for entry in manifest["components"] if entry["role"] == "band" and "ring" in entry["supported_kinds"]]
    ring_gems = [entry for entry in manifest["components"] if entry["role"] == "gemstone" and "ring" in entry["supported_kinds"]]
    styles = {style for band in bands for style in band["supported_styles"]}
    metals = {metal for band in bands for metal in band["supported_materials"]}
    metal_labels = {_normalize(metal): metal for metal in metals}
    metal_labels.update(_METAL_ALIASES)
    live_metal_names = {
        re.sub(r"^\d+\s*(?:karat|kt|k)\s+", "", _normalize(str(row.get("metal", ""))))
        for row in materials
    }
    available_metals = metals & {metal_labels.get(name, name) for name in live_metal_names}
    metal = _select(text, metal_labels, None if _CHANGE_METAL.search(text) else previous.get("metal"))
    if metal not in available_metals:
        metal = None

    gem_labels = {gem: gem for entry in ring_gems for gem in entry["supported_materials"]}
    available_gems = {str(row.get("gem", "")).casefold() for row in inventory if int(row.get("qty", 0) or 0) > 0}
    requested_gem = _select(text, gem_labels)
    gem = _select(text, gem_labels, previous.get("gem"))
    style_labels = {**{style: style for style in styles}, **_STYLE_ALIASES}
    explicit_style = _select(text, style_labels)
    style = _select(text, style_labels, previous.get("style"))
    if requested_gem and explicit_style is None and style == "plain":
        style = None
    compatible_styles = styles
    if gem and gem != "none":
        compatible_styles = {
            option for component in ring_gems if gem in component["supported_materials"]
            for option in component["supported_styles"] if option != "tennis" or gem == "diamond"
        } & styles
        if style is None and len(compatible_styles) == 1:
            style = next(iter(compatible_styles))
    if style == "plain" and not requested_gem:
        gem = "none"
    elif style == "tennis" and (not requested_gem or requested_gem == "diamond"):
        gem = "diamond"
    elif gem == "none":
        gem = None

    if style not in styles or (style == "plain" and gem != "none") or (style == "tennis" and gem != "diamond"):
        style = None
    return RingChoices(
        metal=metal, style=style, gem=gem, ring_size=resolve_ring_size(question, current),
        options={
            "metal": [option.replace("-", " ").capitalize() for option in sorted(available_metals)],
            "style": [option.capitalize() for option in sorted(compatible_styles)],
            "gem": [option.capitalize() for option in sorted(available_gems & gem_labels.keys())],
        },
    )
