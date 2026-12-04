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
  collects the customer's ring metal, style, and US ring size when needed, selects components, plans
  the assembly, and maps material appearances.
- requirements: The customer is starting or revising a storefront jewelry brief,
  asks which options the storefront builder supports, or is answering a follow-up
  question about their saved brief. The Requirements Agent collects preferences,
  checks required fields and consistency, and offers verified options. It does
  not render, order, or promise stock.
- knowledge: The customer asks a factual jewelry question. Route it to the RAG
  Agent, and choose response_mode as text, image, or both.
- database: The customer asks about live jewelry catalog or inventory records,
  such as current stock, product details, or listed prices. Route it to the
  read-only Database Agent. It cannot change records or access orders, events,
  or personal/account data.
- clarification: The request is unsupported or unclear. Supply one concise
  question or explain which SheCraft service the customer can request.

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
- jewelry_design: "Generate a 3D preview of a gold sapphire ring" -> jewelry_design.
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

    raise RuntimeError("No configured LLM for supervisor routing")
