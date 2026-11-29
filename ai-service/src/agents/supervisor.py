"""Decide whether a request is ready for the 3D agent."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel
from sklearn.feature_extraction.text import TfidfVectorizer


SUPERVISOR_SYSTEM_PROMPT = """
You supervise the SheCraft 3D Configuration Agent. Choose one route:

- jewelry_design: The customer wants to create or revise a 3D ring or bracelet.
  Route preference changes and brief confirmations for an active design here.
  The 3D Configuration Agent selects components, plans the assembly, and maps
  material appearances. It can ask for missing design details.
- clarification: The request is unsupported or you cannot tell what 3D task
  the customer intends. Supply one concise question or explain which supported
  preview they can request in the clarification field.
- knowledge: The customer asks for information about jewelry, such as care,
  gemstones, or how to take a measurement. End the 3D workflow so the calling
  application can handle that question.

Use the current design and recent conversation to interpret follow-ups. Answer
in the customer's language when asking for clarification. Return only the route
and any customer-facing clarification. Do not invent stock, component IDs,
measurements, or assets.
"""


class SupervisorDecision(BaseModel):
    route: Literal["knowledge", "jewelry_design", "clarification"]
    clarification: str | None = None


def nearest_text(query: str, candidates: list[str]) -> tuple[str | None, float]:
    candidates = [candidate for candidate in candidates if candidate.strip()]
    if not candidates:
        return None, 0.0
    vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True)
    matrix = vectorizer.fit_transform([query, *candidates])
    scores = (matrix[1:] @ matrix[0].T).toarray().ravel()
    index = int(scores.argmax())
    return candidates[index], float(scores[index])


def decide_3d_route(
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
    if knowledge_score > design_score:
        return SupervisorDecision(route="knowledge")
    if design_score or current_design:
        return SupervisorDecision(route="jewelry_design")
    return SupervisorDecision(
        route="clarification",
        clarification="Would you like to create or revise a 3D ring or bracelet?",
    )
