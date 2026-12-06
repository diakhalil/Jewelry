"""Validate a model-proposed patch against the store catalog before committing a brief."""

from collections import defaultdict
import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .catalog import Catalog, Option, folded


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
    deferred: list[Preference] = Field(default_factory=list, description=(
        "Customer choices saved before their parent choice (e.g. cut before color). "
        "They are checked automatically once the parent is selected; they are not rejected."))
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


def implied_jewelry_type(preferences, catalog: Catalog):
    """A choice offered for only one piece (e.g. a ring-only style) implies that piece."""
    for pref in preferences:
        if pref.intent == "excluded" or pref.field == "jewelry_type":
            continue
        kinds = {
            kind for rule in catalog.rules
            if rule.field == pref.field and rule.options is not None and "jewelry_type" in rule.when
            and rule.match_option(pref.value, [Option(value=o) for o in rule.options], pref.amount, pref.unit)
            for kind in rule.when["jewelry_type"]
        }
        if len(kinds) == 1:
            return kinds.pop()
    return None


def answer_open_panel(previous: Brief, replacements, catalog: Catalog, shown=None):
    """Save a selection from the panel the customer was shown under that panel's field.

    A model can file a displayed option under a field that does not apply to this
    piece (e.g. a ring color as the birthstone field stone_color). When the value is
    exactly one of the shown options and its field has no rule for this piece, it is
    the answer to the open panel.
    """
    field, options = shown or (previous.option_field, previous.options)
    panel = {folded(option) for option in options}
    if not field or not panel:
        return list(replacements)
    context = catalog_context(previous, catalog, {})
    fixed = []
    for pref in replacements:
        applies = any(rule.matches(context) for rule in catalog.rules if rule.field == pref.field)
        if pref.field != field and not applies and folded(pref.value) in panel:
            pref = pref.model_copy(update={"field": field})
        fixed.append(pref)
    return fixed


def apply_update(previous: Brief, update: ReviseDesignBrief, catalog: Catalog, message: str, shown=None):
    """`shown` is the (field, options) panel the customer answered, when it differs from previous."""
    brief, rejected, context = _apply_update(previous, update, catalog, message, shown)
    refiled = refile_misplaced_choices(update, brief, rejected, context, catalog)
    if refiled is not None:
        brief, rejected, _ = _apply_update(previous, refiled, catalog, message, shown)
    return brief, rejected


def refile_misplaced_choices(update, brief, rejected, context, catalog):
    """Refile a choice saved under a field that does not exist for this piece.

    E.g. a ring's sapphire color filed as the birthstone field stone_color. It moves only
    when its value is exactly an option of one still-open field for this piece.
    """
    open_fields = list(dict.fromkeys([*brief.pending_options, *brief.missing]))
    choices = {field: {folded(c) for c in catalog.choices_for(field, context)} for field in open_fields}
    moves = {}
    for item in rejected:
        if any(rule.matches(context) for rule in catalog.rules if rule.field == item["field"]):
            continue  # the field applies here; the value itself was rejected
        targets = [field for field, labels in choices.items() if folded(item["value"]) in labels]
        if len(targets) == 1:
            moves[(item["field"], folded(item["value"]))] = targets[0]
    if not moves:
        return None
    return update.model_copy(update={"replacements": [
        pref.model_copy(update={"field": moves[(pref.field, folded(pref.value))]})
        if (pref.field, folded(pref.value)) in moves else pref
        for pref in update.replacements
    ]})


def _apply_update(previous: Brief, update: ReviseDesignBrief, catalog: Catalog, message: str, shown=None):
    base = Brief() if update.new_design else previous
    if not any(p.field == "jewelry_type" and p.intent != "excluded"
               for p in [*base.preferences, *update.replacements]):
        kind = implied_jewelry_type([*update.replacements, *base.preferences], catalog)
        if kind:
            update = update.model_copy(update={"replacements": [
                *update.replacements, Preference(field="jewelry_type", value=kind, intent="required")]})
    update = update.model_copy(update={"replacements": answer_open_panel(base, update.replacements, catalog, shown)})
    saved, changes = group(base.preferences), group(update.replacements)
    for pref in base.deferred:
        # A choice made before its parent (e.g. a cut before the color) is re-checked
        # every turn until its catalog options can be determined.
        if pref.field not in changes and pref.field not in update.clear_fields:
            changes[pref.field].append(pref)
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
        if (changes[field] and any(rule.matches(context) for rule in rules)
                and not any(catalog.rule_is_active(rule, context) for rule in rules)):
            # Its parent choices are not selected yet, so it cannot be judged.
            brief.deferred.extend(p for p in changes[field] if p.intent != "excluded")
            changes[field] = []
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

    # A prior turn can contain a pending child field created before its parent
    # was selected (for example, color before stone). Drop it once the catalog
    # dependency check says that field is not currently reachable.
    brief.pending_options = list(dict.fromkeys(
        field for field in pending
        if any(rule.field == field and catalog.rule_is_active(rule, context) for rule in catalog.rules)
    ))
    active = {p.field for p in brief.preferences if p.intent != "excluded"}
    active_required_fields = [
        rule.field for rule in catalog.rules
        if rule.required and catalog.rule_is_active(rule, context)
    ]
    # The catalog may describe both a physical inner diameter and a US ring
    # size. They are alternatives for fitting the same ring, not two separate
    # questions. Keep the customer's supplied sizing system; otherwise ask for
    # only the first active sizing field in catalog order.
    sizing_fields = {"measurement", "ring_size"}
    selected_sizing_field = next((field for field in ("measurement", "ring_size") if field in active), None)
    if selected_sizing_field is None:
        selected_sizing_field = next((field for field in active_required_fields if field in sizing_fields), None)
    if selected_sizing_field is not None:
        brief.pending_options = [
            field for field in brief.pending_options
            if field not in sizing_fields or field == selected_sizing_field
        ]
    brief.missing = list(dict.fromkeys(
        field for field in active_required_fields
        if field not in active and (
            field not in sizing_fields or selected_sizing_field is None or field == selected_sizing_field
        )
    ))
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
    return brief, rejected, context
