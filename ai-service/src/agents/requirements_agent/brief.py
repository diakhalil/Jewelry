"""Customer brief schemas and deterministic merging, independent of catalog menus."""

from typing import Literal
import re
from pydantic import BaseModel, Field, model_validator

Facet = Literal["jewelry_type", "style", "metal", "stone", "birth_month", "cut", "chain", "measurement",
                "budget_max", "budget_min", "personalization", "charm", "occasion", "other",
                "stone_count", "side_stone_1", "side_stone_2", "side_stone_3", "lettering_style", "charm_color",
                "charm_text", "earring_shape", "stone_color", "color", "backing", "setting", "band_width", "ring_size",
                # Aurora Band: one color per stone position.
                "stone_color_1", "stone_color_2", "stone_color_3"]

class Preference(BaseModel):
    field: Facet
    value: str = Field(description="Customer's choice, with its original meaning and units.")
    intent: Literal["required", "preferred", "delegated", "excluded"]
    delegation_quote: str | None = Field(default=None, description="For a newly delegated choice, quote the customer's exact words granting that choice.")
    amount: float | None = Field(default=None, allow_inf_nan=False, description="Numeric budget or measurement, if supplied.")
    unit: str | None = Field(default=None, description="Currency code or measurement unit, e.g. USD, mm or in.")

    @model_validator(mode="after")
    def normalize_choice(self):
        if self.intent == "excluded":
            # Store the excluded object itself, so "no pearls" reads as "pearls - excluded".
            if self.field == "stone" and self.value.strip().casefold() == "none":
                self.value = "stones"
            else:
                self.value = re.sub(r"^(?:no|without)\s+", "", self.value.strip(), flags=re.IGNORECASE)
        if self.field != "measurement" or self.intent in ("excluded", "delegated"):
            return self
        aliases = {"millimeters": "mm", "millimetres": "mm", "millimeter": "mm", "millimetre": "mm",
                   "centimeters": "cm", "centimetres": "cm", "centimeter": "cm", "centimetre": "cm",
                   "inches": "in", "inch": "in"}
        if self.unit:
            unit = self.unit.strip().lower()
            self.unit = aliases.get(unit, unit)
        # Fill missing structured values only from a single explicit number + unit.
        # A bare ring size (e.g. "US 7") must never become an inferred diameter.
        matches = re.findall(r"(-?\d+(?:\.\d+)?)\s*(mm|cm|inches|inch|in|millimet(?:er|re)s?|centimet(?:er|re)s?)\b",
                             self.value, re.IGNORECASE)
        if len(matches) == 1:
            amount, unit = matches[0]
            if self.amount is None:
                self.amount = float(amount)
            if not self.unit:
                self.unit = aliases.get(unit.lower(), unit.lower())
        return self


class Brief(BaseModel):
    preferences: list[Preference] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    pending_options: list[str] = Field(default_factory=list)
    next_question: str | None = None
    review_reasons: dict[str, str] = Field(default_factory=dict)
    option_field: str | None = None
    options: list[str] = Field(default_factory=list)
    status: Literal["collecting", "ready", "needs_review"] = "collecting"

    def choices(self, field: str) -> list[Preference]:
        return [p for p in self.preferences if p.field == field and p.intent != "excluded"]

    def value(self, field: str) -> str:
        return next((p.value.strip().casefold() for p in self.choices(field) if p.intent != "delegated"), "")

    @property
    def jewelry_type(self) -> str:
        return self.value("jewelry_type")


class RequirementsUpdate(BaseModel):
    """LLM decisions for this turn, validated and merged without inventing choices."""
    informational: bool = False
    new_design: bool = False
    replacements: list[Preference] = Field(default_factory=list)
    clear_fields: list[Facet] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    reply: str = Field(min_length=1, description="The complete customer-facing response, including a context-dependent question when needed.")
    # Catalog field names (e.g. stone_color_1) are defined in MySQL, not by this enum.
    options_requested: str | None = None
    missing: list[Facet] = Field(default_factory=list, description="Missing decisions identified by the agent for this customer's requested design.")
    question: str | None = None
    options: list[str] = Field(default_factory=list, description="Only choices verified by a tool in this turn. Leave empty if no grounded options are available.")
    option_field: str | None = Field(default=None,
        description="The catalog field your question asks about; the options panel shows this field.")
    ready: bool = False


def missing_fields(brief: Brief) -> list[str]:
    """Return missing decisions already identified by the LLM, without ordering questions."""
    return list(brief.missing)


def configuration_issues(brief: Brief) -> list[tuple[str | None, str]]:
    issues = []
    for p in brief.preferences:
        if p.intent == "excluded":
            continue
        if p.amount is not None and p.amount <= 0:
            issues.append((p.field, "positive_amount_required"))
        if p.field in {"measurement", "budget_min", "budget_max"} and p.amount is not None and not p.unit:
            issues.append((p.field, "measurement_or_currency_unit_required"))
        if any(other.intent == "excluded" and other.field == p.field and other.value.casefold() == p.value.casefold()
               for other in brief.preferences):
            issues.append((p.field, "included_and_excluded"))
    for field in {p.field for p in brief.preferences}:
        choices = {p.value.casefold() for p in brief.choices(field) if p.intent == "required"}
        if len(choices) > 1:
            issues.append((field, "multiple_required_values"))
    minimum = next(iter(brief.choices("budget_min")), None)
    maximum = next(iter(brief.choices("budget_max")), None)
    if minimum and maximum and minimum.amount is not None and maximum.amount is not None:
        if minimum.unit != maximum.unit or minimum.amount > maximum.amount:
            issues.append(("budget_max", "invalid_budget_range"))
    return list(dict.fromkeys(issues))


def inconsistencies(brief: Brief) -> list[str]:
    return list(dict.fromkeys([*brief.conflicts, *(f"{field}: {reason}" for field, reason in configuration_issues(brief))]))


def apply_update(previous: Brief, update: RequirementsUpdate, message: str = "") -> tuple[Brief, str]:
    """Apply only structured changes, retaining unspecified facts and unknown catalog choices."""
    base = Brief() if update.new_design else previous
    replaced = {p.field for p in update.replacements} | set(update.clear_fields)
    preferences = [p.model_copy(deep=True) for p in base.preferences if p.field not in replaced]
    preferences.extend(p.model_copy(deep=True) for p in update.replacements)
    brief = Brief(
        preferences=preferences, conflicts=update.conflicts, missing=list(update.missing),
        next_question=update.question, option_field=update.option_field or update.options_requested,
        options=list(dict.fromkeys(update.options)),
        status="ready" if update.ready and not update.missing and not update.conflicts else "collecting",
    )
    issues = configuration_issues(brief)
    if issues:
        brief.status = "needs_review"
        brief.conflicts = list(dict.fromkeys([*brief.conflicts, *(f"{field}: {reason}" for field, reason in issues)]))
        brief.options = []
    return brief, update.reply


def menu_update(brief: Brief, message: str) -> None:
    """Compatibility entry point. All selections now go through the LLM."""
    return None
