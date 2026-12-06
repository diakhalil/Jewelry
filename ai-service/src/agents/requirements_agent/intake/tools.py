"""Execute the requirements specialist's chosen operation on the turn-local draft."""

from .brief import ReviseDesignBrief, apply_update

REQUIREMENTS_TOOLS = [ReviseDesignBrief]


def revise(draft, arguments, catalog, message, shown=None):
    brief, rejected = apply_update(draft, ReviseDesignBrief.model_validate(arguments), catalog, message, shown)
    return brief, {"brief": brief.model_dump(), "rejected": rejected}


HANDLERS = {ReviseDesignBrief.__name__: revise}
