"""Choose a SheCraft specialist and the requested RAG response mode."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel
from sklearn.feature_extraction.text import TfidfVectorizer

from ..shared.react import agent_callbacks
from ..shared.provider import invoke_provider


SUPERVISOR_SYSTEM_PROMPT = """
You supervise SheCraft's specialist agents. Choose one route:

- jewelry_design: The customer explicitly wants an immediate 3D ring or bracelet
  preview, or is changing an active 3D configuration. The 3D Configuration Agent
  collects the customer's ring metal, style, and US ring size when needed, selects
  components, plans the assembly, maps material appearances, and answers whether a
  proposed ring or bracelet configuration is compatible with the 3D builder.
- requirements: Collect and revise the customer's written design brief for rings,
  necklaces, bracelets or earrings. Route typed builder selections, sizing,
  budget revisions, custom wishes and explicit delegations here. The agent
  verifies storefront choices for the current piece and style, returns a read-only
  options panel and identifies missing details. A ready brief is input to design;
  pricing, inventory confirmation and production approval require separate evidence.
- knowledge: The customer asks a factual jewelry question. Route it to the RAG
  Agent, and choose response_mode as text, image, or both.
- database: The customer asks about live jewelry catalog or inventory records,
  such as current stock, product details, or listed prices. Route it to the
  read-only Database Agent. It cannot change records or access orders, events,
  or personal/account data.
- clarification: The request is unsupported or unclear. Supply one concise
  question or explain which SheCraft service the customer can request.

Routing distinctions:
- A request to collect or revise design preferences, including a stated budget,
  belongs to Requirements. "Can you validate my design?" does not by itself ask
  for a 3D preview; when the design is still being described, Requirements should
  collect or clarify the missing choices. Never imply price, inventory, 3D
  compatibility, or final validation was checked unless the corresponding
  deterministic evidence exists.
- Use jewelry_design for an explicit 3D preview/render request or an explicit
  question about compatibility with the 3D builder. Do not treat ordinary design
  wording such as "diamond ring" or "validate my design" as a 3D request.
- Use database only for a live catalog, quantity, stock, or listed-price question.
  A 3D-builder compatibility question is not a catalog query.

Use the current design and recent conversation to interpret follow-ups. Answer
in the customer's language when asking for clarification. Return only the route,
response mode, and any customer-facing clarification. Do not invent stock,
component IDs, measurements, or assets.
Route an answer to a pending 3D ring design question (such as "silver", "plain", or "8.5")
to jewelry_design so the specialist can continue that preview. A request to learn
how to measure or convert a ring size goes to knowledge.
When a saved requirements brief has a pending option_field, interpret a short
selection using that brief's options and recent conversation. Continue requirements
for its gemstone, lab-grown color, metal, cut, or style selections. A complete
storefront brief also stays with requirements for revisions. Select jewelry_design
only for an explicit request to render or revise a 3D preview, or a reply to an
active current_design. A ring design preference alone does not request a render.

Choose response_mode from what the customer asks to receive:
- text: a written factual answer with no picture requested. Example: "How do I
  clean pearl jewelry?" -> knowledge, text.
- image: the customer explicitly wants to see a picture/photo/image, without
  asking for a written explanation. Example: "Show me a photo of moonstone" ->
  knowledge, image.
- both: the customer asks for factual explanation and a picture. Example:
  "Explain moonstone's blue flash and show me a picture" -> knowledge, both.
- requirements: "I want a silver necklace under $150" or "What charms can I
  choose?" -> requirements. A short answer like "18 inches" continues the
  active requirements brief.
- requirements: "I want a 14K gold solitaire ring under $10. Can you validate
  my design?" -> requirements when no completed, trusted configuration is
  available. Ask for missing brief choices; do not route to a 3D preview or claim
  that the budget was checked.
- jewelry_design: "Generate a 3D preview of a gold sapphire ring" -> jewelry_design.
- jewelry_design: "Is this ring compatible with the 3D generator?" -> jewelry_design,
  using the current design when available; ask for the design details if it is absent.
- A 3D-builder compatibility question is not a catalog-availability question, even
  when it mentions components or a catalog. Do not answer it with a catalog search.
- database: "How many sapphires are in stock?" or "What is the listed price of
  silver?" -> database. "What is sapphire's hardness?" -> knowledge, text.
Treat "pic", "photo", "picture", "image", and "show me what it looks like"
as explicit image requests. If they ask only what something looks like, choose
image. For a factual question without a visual request, choose text. Do not
assume they want a picture merely because the subject is visual.
"""


class SupervisorDecision(BaseModel):
    route: Literal["knowledge", "database", "requirements", "jewelry_design", "clarification"]
    clarification: str | None = None
    response_mode: Literal["text", "image", "both"] = "text"


def requested_response_mode(question: str) -> Literal["text", "image", "both"]:
    """Choose a sensible local fallback mode when no language model is configured."""
    normalized = question.casefold()
    image_request = bool(re.search(
        r"\b(images?|pictures?|photos?|pics?|visuals?|illustrations?)\b|"
        r"\blooks? like\b|\blet me see\b",
        normalized,
    ))
    if not image_request:
        return "text"

    text_request = any(term in normalized for term in (
        "explain", "tell me", "what is", "what are", "how does", "how do",
        "why does", "compare", "difference", "describe", "hardness", "properties",
        "birthstone", "care", "meaning", "history", "color", "colour", "cut",
    ))
    return "both" if text_request else "image"


def nearest_text(query: str, candidates: list[str]) -> tuple[str | None, float]:
    candidates = [candidate for candidate in candidates if candidate.strip()]
    if not candidates:
        return None, 0.0
    vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True)
    matrix = vectorizer.fit_transform([query, *candidates])
    scores = (matrix[1:] @ matrix[0].T).toarray().ravel()
    index = int(scores.argmax())
    return candidates[index], float(scores[index])


def decide_route(
    question: str,
    current_design: dict[str, Any] | None,
    conversation_history: list[dict[str, str]],
    model: Any | None,
    requirements_brief: dict[str, Any] | None = None,
) -> SupervisorDecision:
    if model is not None:
        structured = model.with_structured_output(SupervisorDecision).with_config(
            {"callbacks": agent_callbacks("supervisor"), "metadata": {"shecraft_agent": "supervisor"}}
        )
        return invoke_provider(structured, [
            SystemMessage(content=SUPERVISOR_SYSTEM_PROMPT),
            HumanMessage(content=(
                f"Live request: {question}"
                f"\nCurrent design: {json.dumps(current_design)}"
                f"\nSaved customer requirements brief: {json.dumps(requirements_brief)}"
                f"\nRecent conversation: {json.dumps(conversation_history)}"
            )),
        ])

    _, knowledge_score = nearest_text(question, [
        "gemstone care cleaning durability symbolism birthstone everyday wear measure ring size sizing",
        "jewelry care gemstone hardness setting maintenance sizing guide",
    ])
    _, design_score = nearest_text(question, [
        "generate create design make build ring bracelet jewelry model 3d tennis",
        "change customize metal gemstone size ring size band setting",
    ])
    _, database_score = nearest_text(question, [
        "live database catalog product price current inventory stock quantity available items",
        "jewelry item details material stone stock levels listed product prices",
    ])
    response_mode = requested_response_mode(question)
    normalized = question.casefold()
    if response_mode != "text":
        design_intent = any(term in normalized for term in (
            "create", "design", "generate", "build", "customize", "configure", "3d preview",
        ))
        if not design_intent:
            return SupervisorDecision(route="knowledge", response_mode=response_mode)
    has_3d_reference = bool(re.search(
        r"\b(?:3d|three[ -]?d|blender|3d\s+builder|3d\s+generator)\b", normalized,
    ))
    has_compatibility_intent = bool(re.search(
        r"\b(?:compatib\w*|fit|fits|work with|supported by|support)\b", normalized,
    ))
    if has_3d_reference and has_compatibility_intent:
        return SupervisorDecision(route="jewelry_design")
    database_cues = (
        "in stock", "stock level", "inventory", "our catalog", "listed price",
        "database", "records", "available quantity",
    )
    if any(cue in normalized for cue in database_cues) or (
        database_score > max(knowledge_score, design_score)
    ):
        return SupervisorDecision(route="database")
    explicit_3d = re.search(r"\b(?:3d|preview|render|visuali[sz]e)\b", normalized)
    if explicit_3d or (current_design and re.search(r"\b(?:change|switch|make|change it)\b", normalized)):
        return SupervisorDecision(route="jewelry_design")
    if requirements_brief and requirements_brief.get("preferences") and re.match(
        r"\s*(?:actually|instead|change|switch|make\s+it|no)\b", normalized,
    ):
        return SupervisorDecision(route="requirements")
    if (
        requirements_brief
        and requirements_brief.get("preferences")
        and requirements_brief.get("status") == "collecting"
        and len(normalized.split()) <= 8
        and not re.match(r"\s*(?:what|how|why|when|where|who|can|could|tell\s+me|explain)\b", normalized)
    ):
        return SupervisorDecision(route="requirements")
    requirements_intent = re.search(
        r"\b(?:custom\s+order|order|budget|personaliz\w*|pick\s+.+\s+for\s+me|"
        r"what\s+(?:(?:other|available|supported)\s+)?(?:styles?|options|charms?|chains?|metals?|lengths?|sizes?|cuts?)\b|"
        r"which\s+(?:style|chain|charm|metal|length|size|cut|backing)\b|"
        r"(?:i|we)\s+(?:want|need|would\s+like|am\s+looking\s+for)\b.{0,80}\b(?:ring|necklace|bracelet|earrings?)\b)",
        normalized,
    )
    if requirements_intent:
        return SupervisorDecision(route="requirements")
    if knowledge_score > design_score:
        return SupervisorDecision(
            route="knowledge", response_mode=response_mode,
        )
    if not current_design and not design_score and re.match(
        r"\s*(what|how|why|when|where|which|who|can|could|tell me|explain)\b",
        question,
        re.IGNORECASE,
    ):
        return SupervisorDecision(route="knowledge", response_mode=response_mode)
    if design_score or current_design:
        return SupervisorDecision(route="jewelry_design")
    return SupervisorDecision(
        route="clarification",
        clarification="Would you like to create or revise a 3D ring or bracelet?",
    )
