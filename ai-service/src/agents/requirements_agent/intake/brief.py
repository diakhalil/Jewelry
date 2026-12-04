"""Validate a model-proposed patch against the store catalog before committing a brief."""

from collections import defaultdict
import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .catalog import Catalog, folded


class Preference(BaseModel):
    field: str
    value: str = Field(min_length=1, coerce_numbers_to_str=True)
    intent: Literal["required", "preferred", "delegated", "excluded"]
    delegation_quote: str | None = None
    amount: float | None = Field(default=None, allow_inf_nan=False)
    unit: str | None = None

    @model_validator(mode="before")
    @classmethod
    def format_numeric_choice(cls, data):
        if isinstance(data, dict) and not data.get("value") and data.get("amount") is not None and data.get("unit"):
            return {**data, "value": f"{data['amount']} {data['unit']}"}
        return data


class Brief(BaseModel):
    preferences: list[Preference] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    validation_issues: dict[str, str] = Field(default_factory=dict)
    pending_options: list[str] = Field(default_factory=list)
    next_question: str | None = None
    review_reasons: dict[str, str] = Field(default_factory=dict)
    option_field: str | None = None
    options: list[str] = Field(default_factory=list)
    status: Literal["collecting", "ready", "needs_review"] = "collecting"


class ReviseDesignBrief(BaseModel):
    """Save explicit changes from this message and discover the next missing inputs.
    Unmentioned fields persist. Return every still-active choice for a replaced field.
    Use a customer's exact quote for a delegation and structured amount/unit for sizes and budgets."""
    replacements: list[Preference] = Field(default_factory=list)
    clear_fields: list[str] = Field(default_factory=list)
    new_design: bool = False
    conflicts: list[str] | None = Field(default=None, description="Still-unresolved customer contradictions. Omit to preserve, [] to resolve.")


class ContextValue(BaseModel):
    field: str
    value: str


class LookupSupportedOptions(BaseModel):
    """Look up store choices for one field and show them in the read-only options panel.
    Context overrides allow exploring another piece/style without editing the saved design."""
    field: str
    search: str | None = Field(default=None, coerce_numbers_to_str=True, description="Specific customer term or catalog ID to verify. Omit for a list of options.")
    context: list[ContextValue] = Field(default_factory=list)


def match_choice(pref, rule, options, message, existing):
    if pref.intent == "excluded":
        return pref
    if pref.intent == "delegated":
        quoted = folded(pref.delegation_quote or "")
        return pref if rule.delegatable and options != [] and (existing or quoted and quoted in folded(message)) else None
    if rule.numeric and (pref.amount is None or pref.amount <= 0):
        return None
    if rule.max_length and len(pref.value.strip()) > rule.max_length:
        return None
    if options is None:
        return pref
    option = rule.match_option(pref.value, options, pref.amount, pref.unit)
    if option is None:
        return None
    fields = {"value": option.value}
    if rule.unit:
        fields.update(amount=float(option.value.split()[0]), unit=rule.unit)
    return pref.model_copy(update=fields)


def validate_choices(candidates, available, message, existing=False):
    accepted, rejected = [], []
    for pref in candidates:
        for rule, options in available:
            valid = match_choice(pref, rule, options, message, existing)
            if valid is not None:
                accepted.append(valid)
                break
        else:
            rejected.append(pref)
    return accepted, rejected


def add_context(context, pref, options):
    if pref.intent == "excluded":
        return
    selected = [o for o in options if pref.intent == "delegated" or folded(o.value) == folded(pref.value)]
    values = context.setdefault(pref.field, set())
    values.update(folded(o.value) for o in selected)
    if pref.intent != "delegated":
        values.add(folded(pref.value))
    for option in selected:
        for key, value in option.attributes.items():
            context.setdefault(key, set()).add(folded(value))


def catalog_context(brief, catalog, overrides):
    """Resolve a hypothetical lookup without changing the saved choices."""
    context = {}
    saved = group(brief.preferences)
    for field in catalog.field_order():
        rules = catalog.matching(field, context)
        options = [o for rule in rules for o in catalog.options(rule, context) or []]
        if field in overrides:
            add_context(context, Preference(field=field, value=overrides[field], intent="preferred"), options)
            continue
        for pref in saved[field]:
            if any(match_choice(pref, rule, catalog.options(rule, context), "", existing=True) for rule in rules):
                add_context(context, pref, options)
    return context


def group(preferences):
    fields = defaultdict(list)
    for pref in preferences:
        fields[pref.field].append(pref)
    return fields


def apply_update(previous: Brief, update: ReviseDesignBrief, catalog: Catalog, message: str):
    base = Brief() if update.new_design else previous
    saved, changes = group(base.preferences), group(update.replacements)
    context, rejected = {}, []
    brief = Brief(conflicts=base.conflicts if update.conflicts is None else update.conflicts)
    pending = dict.fromkeys(base.pending_options)
    known = {rule.field for rule in catalog.rules}
    brief.preferences.extend(p for p in base.preferences if p.field not in known and p.field not in update.clear_fields)
    rejected.extend(p.model_dump() for p in update.replacements if p.field not in known)
    for field in catalog.field_order():
        rules = catalog.matching(field, context)
        available = [(rule, catalog.options(rule, context)) for rule in rules]
        options = [o for _, rows in available for o in rows or []]

        if field in ("budget_min", "budget_max") and message:
            previous_unit = next((p.unit for p in saved[field] if p.unit), None)
            for index, pref in enumerate(changes[field]):
                if not pref.unit or not re.search(r"\b" + re.escape(pref.unit) + r"\b", message, re.I):
                    changes[field][index] = pref.model_copy(update={"unit": previous_unit})
        proposed, invalid = validate_choices(changes[field], available, message)
        rejected.extend(pref.model_dump() for pref in invalid)
        distinct = {folded(p.value) for p in proposed if p.intent != "excluded"}
        ambiguous = len(distinct) > 1 and field != "other"
        failed = bool(invalid) or ambiguous
        if failed and rules:
            pending[field] = None
        elif proposed or field in update.clear_fields or not rules:
            pending.pop(field, None)
        if failed or not proposed and field not in update.clear_fields:
            proposed, _ = validate_choices(saved[field], available, message, existing=True)
        brief.preferences.extend(proposed)
        for pref in proposed:
            add_context(context, pref, options)
            if any(rule.review for rule in rules) and pref.intent != "excluded":
                brief.review_reasons[field] = "Custom request for design review"

    brief.pending_options = list(pending)
    active = {p.field for p in brief.preferences if p.intent != "excluded"}
    brief.missing = list(dict.fromkeys(rule.field for rule in catalog.rules
                         if rule.required and rule.matches(context) and rule.field not in active))
    budgets = {p.field: p for p in brief.preferences if p.amount is not None and p.intent != "excluded"}
    low, high = budgets.get("budget_min"), budgets.get("budget_max")
    for budget in (low, high):
        if budget and not budget.unit:
            brief.validation_issues[budget.field] = "Confirm the budget currency"
    if low and high and (low.unit != high.unit or low.amount > high.amount):
        brief.validation_issues["budget_max"] = "Budget range or currencies disagree"
    for pref in brief.preferences:
        if pref.intent == "excluded" and folded(pref.value) in context.get(pref.field, set()):
            brief.validation_issues[pref.field] = "Choice also excluded"
    blockers = [*brief.pending_options, *brief.validation_issues, *brief.missing]
    if blockers:
        brief.option_field = blockers[0]
        brief.options = catalog.choices_for(brief.option_field, context)
    elif not brief.conflicts:
        brief.status = "needs_review" if brief.review_reasons else "ready"
    return brief, rejected
