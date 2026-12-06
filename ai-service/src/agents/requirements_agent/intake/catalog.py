"""Resolve builder rules and in-stock choices from the store's MySQL-backed catalog."""

import os
import re
from graphlib import TopologicalSorter

import httpx
from pydantic import BaseModel, Field


def folded(value):
    return str(value).strip().casefold()


_LENGTH_UNITS = {"mm": 1, "cm": 10, "in": 25.4}
_UNIT_NAMES = {
    **dict.fromkeys(("millimeter", "millimeters", "millimetre", "millimetres"), "mm"),
    **dict.fromkeys(("centimeter", "centimeters", "centimetre", "centimetres"), "cm"),
    **dict.fromkeys(("inch", "inches"), "in"),
}
_LENGTH = re.compile(
    r"(?:(?:inner )?diameter\s*|length\s*)?(\d+(?:\.\d+)?)\s*([a-z]+)"
    r"(?:\s+(?:(?:inner )?diameter|length))?"
)


def resolve_label(text, labels, min_word=4):
    """Resolve a partial or near spelling of a catalog name to its one matching label.

    Words are compared by their first five letters, so "celestial" or "solitaire"
    both resolve to "Celeste Solitaire". Ambiguous or unmatched text returns None.
    """
    generic = {"band", "bands", "ring", "rings", "stone", "stones", "style"}

    def stems(value):
        return {word[:5] for word in re.findall(r"[a-z]+", folded(value))
                if len(word) >= min_word and word not in generic}

    wanted = stems(text)
    matches = list(dict.fromkeys(label for label in labels if wanted & stems(label)))
    return matches[0] if len(matches) == 1 else None


def length_in_mm(text, amount, unit):
    """Use explicit units in the value or the structured tool arguments."""
    if amount is None and re.fullmatch(r"\d+(?:\.\d+)?", text):
        # A bare number with a structured unit, e.g. value="14", unit="mm".
        amount = float(text)
    parsed = _LENGTH.fullmatch(text)
    if parsed:
        number, parsed_unit = parsed.groups()
        parsed_unit = _UNIT_NAMES.get(parsed_unit, parsed_unit)
        if parsed_unit not in _LENGTH_UNITS:
            return None
        if unit is None:
            unit = parsed_unit
        if amount is None:
            amount = float(number)
    unit = _UNIT_NAMES.get(folded(unit), folded(unit))
    if amount is None or unit not in _LENGTH_UNITS:
        return None
    length = amount * _LENGTH_UNITS[unit]
    if parsed and abs(length - float(number) * _LENGTH_UNITS[parsed_unit]) > 0.000001:
        return None
    return length


class Option(BaseModel):
    value: str
    when: dict[str, str] = Field(default_factory=dict)
    attributes: dict[str, str] = Field(default_factory=dict)


class Rule(BaseModel):
    field: str
    when: dict[str, list[str]]
    required: bool = True
    delegatable: bool = True
    numeric: bool = False
    review: bool = False
    max_length: int | None = None
    unit: str | None = None
    options: list[str] | None = None
    source: str | None = None
    # Per-gem limit on offered labels, e.g. {"Sapphire": ["blue", "Pink"]}. Gems not
    # listed are unrestricted; stock outside the list stays in MySQL but is not offered.
    options_by_stone: dict[str, list[str]] | None = None

    def stone_allowlist(self, context):
        if not self.options_by_stone:
            return None
        gems = context.get("stone", set())
        lists = [labels for gem, labels in self.options_by_stone.items() if folded(gem) in gems]
        return {folded(label) for labels in lists for label in labels} if lists else None

    def match_option(self, value, options, amount=None, unit=None):
        """Resolve a proposed value to a label from this rule's filtered catalog."""
        text = folded(value)
        if self.unit:
            length = length_in_mm(text, amount, unit)
            if length is None:
                return None
            for option in options:
                size = length_in_mm(folded(option.value), None, None)
                if size is not None and abs(size - length) < 0.000001:
                    return option
            return None
        if self.field.endswith("_count"):
            count = re.fullmatch(r"(\d+)(?:\.0+)?(?:\s+(?:stones?|gems?))?", text)
            text = str(int(count[1])) if count else text
        if self.field == "cut":
            text = re.sub(r"\s+(?:gemstone\s+)?cut$", "", text)
        exact = next((o for o in options if folded(o.value) == text), None)
        if exact is None and self.field == "style":
            label = resolve_label(text, [o.value for o in options])
            exact = next((o for o in options if o.value == label), None)
        return exact

    def matches(self, context, partial=False):
        for key, values in self.when.items():
            if partial and key not in context:
                continue
            if values == ["*"]:
                if not context.get(key):
                    return False
            elif not context.get(key, set()).intersection(map(folded, values)):
                return False
        return True


class Catalog(BaseModel):
    rules: list[Rule] = Field(min_length=1)
    inventory: dict[str, list[Option]]

    def matching(self, field, context):
        return [rule for rule in self.rules if rule.field == field and rule.matches(context, partial=True)]

    def options(self, rule, context):
        """None means free text. An empty list means no catalog choice is available."""
        if rule.source is None:
            return None if rule.options is None else [Option(value=v) for v in rule.options]
        aurora_color_positions = {
            "stone_color_1": "stone",
            "stone_color_2": "side_stone_1",
            "stone_color_3": "side_stone_2",
        }
        if rule.field in aurora_color_positions and "aurora band" in context.get("style", set()):
            gem_field = aurora_color_positions[rule.field]
            selected = context.get(gem_field)
            if not selected:
                return []
            context = {**context, "stone": {next(iter(selected))}}
        if rule.field == "cut" and "aurora band" in context.get("style", set()):
            # Offer only cuts in stock for every selected gem/color pair.
            positions = (
                ("stone", "stone_color_1"),
                ("side_stone_1", "stone_color_2"),
                ("side_stone_2", "stone_color_3"),
            )
            pairs = []
            for gem_field, color_field in positions:
                gem_values, color_values = context.get(gem_field), context.get(color_field)
                if not gem_values or not color_values:
                    return []
                pairs.append((next(iter(gem_values)), next(iter(color_values))))
            if len(pairs) != 3:
                return []
            per_gem = []
            for gem, color in pairs:
                per_gem.append({
                    folded(option.value): option.value
                    for option in self.inventory[rule.source]
                    if folded(option.when.get("stone", "")) == gem
                    and folded(option.when.get("color", "")) == color
                })
            common = set.intersection(*(set(values) for values in per_gem))
            allowed = {folded(value): value for value in rule.options or []}
            labels = per_gem[0]
            return [
                Option(value=allowed.get(cut, labels[cut]))
                for cut in sorted(common)
                if rule.options is None or cut in allowed
            ]
        allowed = {folded(v): v for v in rule.options or []}
        per_stone = rule.stone_allowlist(context)
        values = {}
        for option in self.inventory[rule.source]:
            key = folded(option.value)
            if rule.options is not None and key not in allowed:
                continue
            if per_stone is not None and key not in per_stone:
                continue
            # A child option must not appear until all of its parent selections
            # exist. Otherwise the UI can ask for a color before a gemstone, or
            # offer cuts that belong to a different gemstone.
            if all(k in context and folded(v) in context[k] for k, v in option.when.items()):
                values.setdefault(key, option.model_copy(update={"value": allowed.get(key, option.value)}))
        return list(values.values())

    def rule_is_active(self, rule, context):
        """A required dependent field is active only after its source context is selected."""
        if not rule.matches(context):
            return False
        aurora_color_positions = {
            "stone_color_1": "stone",
            "stone_color_2": "side_stone_1",
            "stone_color_3": "side_stone_2",
        }
        if rule.field in aurora_color_positions and "aurora band" in context.get("style", set()):
            return bool(context.get(aurora_color_positions[rule.field]))
        if rule.field == "cut" and "aurora band" in context.get("style", set()):
            return all(context.get(field) for field in (
                "stone", "side_stone_1", "side_stone_2",
                "stone_color_1", "stone_color_2", "stone_color_3",
            ))
        if rule.source is None:
            return True
        dependencies = {
            key for option in self.inventory.get(rule.source, [])
            for key in option.when
        }
        return dependencies.issubset(context)

    def field_order(self):
        # Process parents before children even when both arrive in the same sentence.
        order = TopologicalSorter()
        owners = {attr: rule.field for rule in self.rules
                  for option in self.inventory.get(rule.source, []) for attr in option.attributes}
        for rule in self.rules:
            deps = set(rule.when)
            for option in self.inventory.get(rule.source, []):
                deps.update(option.when)
            order.add(rule.field, *(owners.get(dep, dep) for dep in sorted(deps)))
        return order.static_order()

    def restricts(self, field, context):
        """True when a catalog rule limits which in-stock labels are offered for `field`."""
        return any(rule.options_by_stone for rule in self.matching(field, context))

    def choices_for(self, field, context):
        return list(dict.fromkeys(option.value for rule in self.matching(field, context)
                                  for option in self.options(rule, context) or []))


def load_catalog() -> Catalog:
    base = os.getenv("SHECRAFT_BACKEND_URL", "http://localhost:5000").rstrip("/")
    response = httpx.get(f"{base}/api/design-catalog", timeout=5)
    response.raise_for_status()
    catalog = Catalog.model_validate(response.json())
    if any(rule.source and rule.source not in catalog.inventory for rule in catalog.rules):
        raise ValueError("Incomplete catalog inventory")
    return catalog
