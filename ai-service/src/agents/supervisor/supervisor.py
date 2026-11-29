"""Choose a SheCraft specialist and the requested RAG response mode."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel
from sklearn.feature_extraction.text import TfidfVectorizer


SUPERVISOR_SYSTEM_PROMPT = """
You supervise SheCraft's specialist agents. Choose one route:

- jewelry_design: The customer wants to create or revise a 3D ring or bracelet.
  Route preference changes and brief confirmations for an active design here.
  The 3D Configuration Agent selects components, plans the assembly, and maps
  material appearances. It can ask for missing design details.
- knowledge: The customer asks a factual jewelry question. Route it to the RAG
  Agent, and choose response_mode as text, image, or both.
- database: The customer asks about live jewelry catalog or inventory records,
  such as current stock, product details, or listed prices. Route it to the
  read-only Database Agent. It cannot change records or access orders, events,
  or personal/account data.
- clarification: The request is unsupported or you cannot tell what 3D task
  the customer intends. Supply one concise question or explain which supported
  preview they can request in the clarification field.

Use the current design and recent conversation to interpret follow-ups. Answer
in the customer's language when asking for clarification. Return only the route,
response mode, and any customer-facing clarification. Do not invent stock,
component IDs, measurements, or assets.

Choose response_mode from what the customer asks to receive:
- text: a written factual answer with no picture requested. Example: "How do I
  clean pearl jewelry?" -> knowledge, text.
- image: the customer explicitly wants to see a picture/photo/image, without
  asking for a written explanation. Example: "Show me a photo of moonstone" ->
  knowledge, image.
- both: the customer asks for factual explanation and a picture. Example:
  "Explain moonstone's blue flash and show me a picture" -> knowledge, both.
- database: "How many sapphires are in stock?" or "What is the listed price of
  silver?" -> database. "What is sapphire's hardness?" -> knowledge, text.
Treat "pic", "photo", "picture", "image", and "show me what it looks like"
as explicit image requests. If they ask only what something looks like, choose
image. For a factual question without a visual request, choose text. Do not
assume they want a picture merely because the subject is visual.
"""


class SupervisorDecision(BaseModel):
    route: Literal["knowledge", "database", "jewelry_design", "clarification"]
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
) -> SupervisorDecision:
    if model is not None:
        structured = model.with_structured_output(SupervisorDecision)
        return structured.invoke(
            f"{SUPERVISOR_SYSTEM_PROMPT}\nLive request: {question}"
            f"\nCurrent design: {json.dumps(current_design)}"
            f"\nRecent conversation: {json.dumps(conversation_history)}"
        )

    _, knowledge_score = nearest_text(question, [
        "gemstone care cleaning durability symbolism birthstone everyday wear measure ring size sizing",
        "jewelry care gemstone hardness setting maintenance sizing guide",
    ])
    _, design_score = nearest_text(question, [
        "generate create design make build ring bracelet jewelry model 3d tennis",
        "change customize metal gemstone size ring size band setting",
    ])
    _, database_score = nearest_text(question, [
        "live database record query catalog product price current inventory stock quantity available items",
        "order history order status event listing database stored records count sales",
    ])
    response_mode = requested_response_mode(question)
    if response_mode != "text":
        design_intent = any(term in question.casefold() for term in (
            "create", "design", "generate", "build", "customize", "configure", "3d preview",
        ))
        if not design_intent:
            return SupervisorDecision(route="knowledge", response_mode=response_mode)
    database_cues = (
        "in stock", "stock level", "inventory", "our catalog", "listed price",
        "database", "records", "available quantity",
    )
    if any(cue in question.casefold() for cue in database_cues) or (
        database_score > max(knowledge_score, design_score)
    ):
        return SupervisorDecision(route="database")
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
