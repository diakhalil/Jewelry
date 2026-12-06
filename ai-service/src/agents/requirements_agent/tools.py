"""Typed requirements tools using technical metadata and the Database Agent."""

from typing import Literal
from threading import Lock

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from .brief import Brief, Preference, inconsistencies

class CatalogEvidence(BaseModel):
    available: bool
    answer: str
    tables: list[str] = Field(default_factory=list)
    row_count: int = 0
    options: list[str] = Field(default_factory=list)


def query_supported_options(
    model, *, jewelry_type: str, catalog: str, field: str | None = None,
    context: dict[str, str] | None = None,
) -> dict:
    """Fetch selectable choices through the schema-grounded Database Agent."""
    from ..db_agent.agent import answer_database_question, query_builder_stone_options

    if model is None:
        raise RuntimeError("A configured model is required for Database Agent delegation")
    field = field or {"configurator": "style", "materials": "metal", "stones": "stone", "charms": "charm"}[catalog]
    context = {key: value for key, value in (context or {}).items() if value}
    if jewelry_type:
        context.setdefault("jewelry_type", jewelry_type)
    stone_fields = {"stone", "side_stone_1", "side_stone_2", "side_stone_3"}
    aurora_color_fields = {"stone_color_1", "stone_color_2", "stone_color_3"}
    if field in stone_fields:
        # Aurora positions are independent choices; previous stones must not
        # narrow the options available for the next position.
        context = {key: value for key, value in context.items() if key not in stone_fields}
    if field in stone_fields | {"color", "cut"} | aurora_color_fields:
        response = query_builder_stone_options(
            field, jewelry_type=jewelry_type, context=context,
        )
        # The builder helper can return an empty-context response before it
        # reaches SQL. Normalize that case here as well as normal query rows;
        # callers should never have to index optional keys in a DB response.
        options = response.get("options")
        if options is None:
            options = [
                str(row.get("option"))
                for row in response.get("rows", [])
                if isinstance(row, dict) and row.get("option") is not None
            ]
        return {
            "field": field,
            **CatalogEvidence(
                available=bool(options),
                answer=response.get("answer") or ", ".join(options) or "No matching in-stock choices were found.",
                tables=response.get("tables") or ["stone"],
                row_count=response.get("row_count", len(options)),
                options=options,
            ).model_dump(),
        }
    question = (
        "Find the live, selectable MySQL options for the current jewelry builder. "
        f"Jewelry type: {jewelry_type!r}. Requested field: {field!r}. "
        f"Relevant already-confirmed builder context: {context!r}. "
        f"Use the approved schema for the {catalog!r} option group and query the source rows. "
    ) + (
        "For the metal field, list every distinct material.metal directly from the material table. "
        "Do not join accessory or a jewelry-type table, and do not filter by jewelry type or other "
        "builder context: material rows are the selectable metal choices. "
        if field == "metal" else ""
    ) + (
        "For the style field, read matching definitions from design_catalog_rule. Filter rule_key "
        "with a style: prefix and the jewelry type inside its JSON applicability. The key format is "
        "style:{JSON}, so do not search for the jewelry type immediately after style:. Extract the "
        "style option labels from definition.options for the matching jewelry_type. "
        if field == "style" else ""
    ) + (
        "For a stone or side-stone field, use one SELECT over in-stock stone rows and return distinct display labels "
        "for both natural and lab-grown stones: natural rows use stone.gem; lab-grown rows use "
        "CONCAT('Lab-grown ', stone.color). Do not split natural and lab-grown choices into separate "
        "queries or omit either group. "
        if field == "stone" else ""
    ) + (
        "Return the display labels exactly as shown by the builder and include those exact labels "
        "in the structured options field, copied from query result values. For fields other than "
        "metal, filter options by confirmed context and current builder rules; do not return unrelated "
        "values from other gemstones or jewelry types. For stones, only include in-stock rows. Natural stone labels "
        "are their gem values; lab-grown builder labels use the prefix 'Lab-grown ' followed by "
        "the row color, with purity='lab grown'. When filtering a confirmed natural stone label, "
        "filter by both gem and purity='real gem'; for a 'Lab-grown ' label, filter by purity='lab grown' "
        "and its matching color. For cuts and gemstone colors, constrain results to the confirmed stone "
        "and cut context where applicable. If a display label differs from a stored column, select a "
        "SQL expression with that exact display label as a result value. Use DISTINCT when listing "
        "choices. For stone, side_stone_1, side_stone_2, or side_stone_3, list all in-stock gem labels independently; "
        "do not filter a position by the chosen center or another position. For the center cut field, use the center stone and ignore side-stone "
        "preferences. For birthstone color/cut fields, use the confirmed birth month and stone color "
        "rather than natural-gem filters. If no matching rows exist, return an empty options list and "
        "say no verified choices were found."
    )
    response = answer_database_question(question, model)
    return {
        "field": field,
        **CatalogEvidence(available=bool(response["options"]), **response).model_dump(),
    }


@tool
def check_required_fields(preferences: list[Preference]) -> dict:
    """Inspect explicit customer facts. Decide necessary missing inputs using the requested design and technical constraints."""
    brief = Brief(preferences=preferences)
    return {"supplied_fields": sorted({p.field for p in brief.preferences}), "validation_issues": inconsistencies(brief)}


@tool
def check_preference_consistency(preferences: list[Preference]) -> dict:
    """Validate positive amounts, explicit units, conflicting required values and exclusions without substituting catalog choices."""
    return {"issues": inconsistencies(Brief(preferences=preferences))}


def build_requirements_tools(model, on_options=None):
    evidence = []
    lock = Lock()

    @tool
    def lookup_supported_options(
        jewelry_type: str = "",
        catalog: Literal["configurator", "materials", "stones", "charms"] = "configurator",
        field: str = "",
        context: dict[str, str] | None = None,
    ) -> dict:
        """Ask the Database Agent for current options from MySQL. Return only values supported by its query evidence."""
        with lock:
            result = query_supported_options(
                model, jewelry_type=jewelry_type, catalog=catalog,
                field=field or None, context=context,
            )
            # Keep the live SQL evidence in the brief returned to the UI. A
            # tool result by itself is visible to the model, but is not part
            # of the response payload consumed by the frontend.
            if on_options is not None and result.get("options"):
                on_options(result)
            return result

    @tool
    def consult_database_agent(question: str) -> dict:
        """Delegate an explicit live catalog, stock or price question, or a request for catalog recommendations. Do not use this to verify facts the customer merely wants recorded in their design brief. Ask a combined question and use the returned evidence once."""
        if model is None:
            raise RuntimeError("A configured model is required for Database Agent delegation")
        with lock:
            from ..db_agent.agent import answer_database_question
            if evidence:
                return {**evidence[0], "reused_evidence": True, "instruction": "Use the existing evidence. Do not repeat catalog delegation this turn. Leave unanswered facts unknown."}
            response = answer_database_question(question, model)
            result = CatalogEvidence(available=True, **response).model_dump()
            evidence.append(result)
            return result

    return [lookup_supported_options, consult_database_agent]


REQUIREMENTS_TOOLS = []
