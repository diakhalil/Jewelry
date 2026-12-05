"""Execute the requirements specialist's chosen operation on the turn-local draft."""

from .brief import LookupSupportedOptions, ReviseDesignBrief, apply_update, catalog_context
from .catalog import folded

REQUIREMENTS_TOOLS = [LookupSupportedOptions, ReviseDesignBrief]


def lookup(draft, arguments, catalog, _message):
    query = LookupSupportedOptions.model_validate(arguments)
    # Hypothetical context applies only to this read. Remove descendants of changed
    # fields so a saved name necklace cannot constrain a question about ring cuts.
    context = catalog_context(draft, catalog, {entry.field: entry.value for entry in query.context})
    rules = catalog.matching(query.field, context)
    options = catalog.choices_for(query.field, context)
    draft = draft.model_copy(update={"option_field": query.field, "options": options})
    result = {"panel_field": query.field, "options": options, "applicable": bool(rules),
              "free_text": any(rule.options is None and not rule.source for rule in rules)}
    if query.search:
        matches = []
        for rule in rules:
            rows = catalog.options(rule, context) or []
            exact = rule.match_option(query.search, rows)
            if exact:
                matches.append(exact.value)
            elif not rule.unit and not rule.field.endswith("_count"):
                matches.extend(o.value for o in rows if folded(query.search) in folded(o.value))
        result["matching_values"] = list(dict.fromkeys(matches))
    return draft, result


def revise(draft, arguments, catalog, message):
    brief, rejected = apply_update(draft, ReviseDesignBrief.model_validate(arguments), catalog, message)
    return brief, {"brief": brief.model_dump(), "rejected": rejected}


HANDLERS = {LookupSupportedOptions.__name__: lookup, ReviseDesignBrief.__name__: revise}
