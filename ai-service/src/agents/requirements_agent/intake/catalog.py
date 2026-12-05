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


def length_in_mm(text, amount, unit):
    """Use explicit units in the value or the structured tool arguments."""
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
        return next((o for o in options if folded(o.value) == text), None)

    def matches(self, context, partial=False):
        return all((partial and key not in context) or
                   context.get(key, set()).intersection(map(folded, values))
                   for key, values in self.when.items())


class Catalog(BaseModel):
    rules: list[Rule] = Field(min_length=1)
    inventory: dict[str, list[Option]]

    def matching(self, field, context):
        return [rule for rule in self.rules if rule.field == field and rule.matches(context, partial=True)]

    def options(self, rule, context):
        """None means free text. An empty list means no catalog choice is available."""
        if rule.source is None:
            return None if rule.options is None else [Option(value=v) for v in rule.options]
        allowed = {folded(v): v for v in rule.options or []}
        values = {}
        for option in self.inventory[rule.source]:
            key = folded(option.value)
            if rule.options is not None and key not in allowed:
                continue
            if all(k not in context or folded(v) in context[k] for k, v in option.when.items()):
                values.setdefault(key, option.model_copy(update={"value": allowed.get(key, option.value)}))
        return list(values.values())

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
