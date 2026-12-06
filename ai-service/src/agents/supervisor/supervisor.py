"""Choose a SheCraft specialist and the requested RAG response mode."""

from __future__ import annotations

import json
from typing import Any, Literal

from langchain_core.messages import HumanMessage
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ..shared.react import run_react_agent


SUPERVISOR_SYSTEM_PROMPT = """
You supervise SheCraft's specialist agents. Choose one route:

- jewelry_design: The customer explicitly wants an immediate 3D ring or bracelet
  preview, asks to see/find the ring or preview for their saved brief, or is
  changing an active 3D configuration. The 3D Configuration Agent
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
- database: The customer asks general live catalog/product questions, such as
  asking which metals, stones, or finished products are currently listed,
  product details, or listed prices. Route it to the
  read-only Database Agent. It cannot change records or access orders, events,
  or personal/account data.
- validation: A focused request to check availability or quantity of named
  components goes directly to Validation V2 using typed database evidence. Do
  not call the 3D Agent or natural-language Database Agent first, even when a
  saved design brief exists. If wording is unclear, ask only for missing details.
- requirements: Collect or revise confirmed preferences. Do not use this route
  for a focused stock check or repeat a stock query handled by Validation V2.
- jewelry_design: Generate a preview or validate a complete custom design using
  its current structured brief and relevant specialist evidence. Do not search
  for an identical finished product as a prerequisite.
- clarification: The request is unsupported or unclear. Supply one concise
  question or explain which SheCraft service the customer can request.

Routing distinctions:
- Decide from the full current message, conversation history and saved state. A
  request to start or describe a jewelry design, such as "I want a ring", belongs
  to Requirements unless the customer explicitly asks for an immediate 3D preview
  or asks a factual live catalog question. Requirements can use its ReAct tools to
  delegate a needed options lookup to Database. Do not route an ordinary design
  request directly to Database just because it names jewelry or needs a choice.
- A direct question about what is currently listed or available belongs to Database.
  A short answer to a catalog choice question asked by Requirements should go to
  Database for live confirmation; the Requirements specialist can then update the
  saved brief from that evidence and Validation V2 can check a confirmed component.
- Route focused component stock/quantity requests directly to Validation V2,
  regardless of saved design context. Complete custom-design validation remains
  a separate request and uses jewelry_design with the current structured brief.
- Separate three intents: finding an existing finished product is a database
  search; recording or changing preferences is Requirements; validating a
  custom design is Validation V2 through the 3D workflow. Never use an exact
  finished-product search as a substitute for component validation.
- An explicit validation request with a current design or saved structured
  brief must reach the 3D workflow so its server-owned handoff can invoke
  Validation V2. Preserve that design and confirmed brief. If no usable design
  context exists, send the customer to Requirements for only missing choices.
- A validation question without a brief/current design does not itself request
  a 3D preview; Requirements should collect the missing design choices. The
  wording “validate my design” does not by itself ask for a 3D preview.
- For custom validation, keep component evidence, renderer compatibility,
  approved mappings, and pricing as separate dependencies. Missing evidence is
  incomplete, not proof that a product or component is unavailable.
- A request to collect or revise design preferences, including a stated budget,
  belongs to Requirements. Never imply price, inventory, 3D compatibility, or
  final validation was checked unless the corresponding evidence exists.
- After Requirements returns a brief, inspect both the customer's current request
  and the returned brief. When a ready brief belongs to an active request to design
  a ring or bracelet, hand it to jewelry_design to prepare the preview immediately.
  The initial "I want a ring/bracelet" or "design me a ring/bracelet" starts that
  active design request. Once the last missing choice is answered and Requirements
  reports status="ready", do not stop at a completed brief or wait for "show me";
  hand it off in the same turn. Also hand off immediately when the customer asks to
  see, show, make, generate, or create the design. The 3D agent must use the
  returned brief and ask only for renderer-required details that are still missing.
  Do not generate while the brief is still collecting a required customer choice.
- Use jewelry_design for a direct request to make, generate, create, or revise a
  ring or bracelet preview, even if the customer omits "3D", or for a question
  about compatibility with the 3D builder.
  An action request to customize a supported preview can start the 3D interview
  even when phrased as a revision and no model has been rendered. Ordinary
  descriptions such as "diamond ring" do not by themselves request rendering.
- General catalog/product and listed-price questions go to database. Focused
  inventory validation goes to Validation V2. A 3D-builder compatibility question
  is not a catalog query.

Use the current design and recent conversation to interpret follow-ups. Answer
in the customer's language when asking for clarification. Return only the route,
response mode, and any customer-facing clarification. Do not invent stock,
component IDs, measurements, or assets.
Route an answer to a pending 3D ring design question (such as "silver", "plain", or "8.5")
to jewelry_design so the specialist can continue that preview. A request to learn
how to measure or convert a ring size goes to knowledge.
An active current design can be an incomplete 3D draft. Its pending_3d_field is
the field the 3D agent asked for. Route the customer's answer to that question,
or confirmation of a draft marked awaiting_confirmation, back to jewelry_design
even when the reply is short or there's also a saved requirements brief.
When a saved requirements brief has a pending option_field, interpret a short
selection using that brief's options and recent conversation, and route to
Requirements so it can apply the selected value. Requirements may delegate a live
database check when needed. A complete storefront brief also stays with requirements
for preference revisions unless it is the just-completed brief for an active request
to design a ring or bracelet; in that case continue to jewelry_design immediately.
An explicit custom-design validation request uses the Validation V2 handoff above.
An isolated factual mention of a jewelry item does not request rendering, but an
active design intake started by "I want a ring/bracelet" proceeds to a preview when
Requirements marks it ready, unless the customer declines a preview.
If the pending choice is a visual gemstone color, cut, shape or dimension for an
active 3D preview, route the selection to jewelry_design so it can update the
preview. Keep unrelated storefront preference selections with Requirements.

Choose response_mode from what the customer asks to receive:
- text: a written factual answer with no picture requested. Example: "How do I
  clean pearl jewelry?" -> knowledge, text.
- image: the customer explicitly wants to see a picture/photo/image, without
  asking for a written explanation. Example: "Show me a photo of moonstone" ->
  knowledge, image.
- both: the customer asks for factual explanation and a picture. Example:
  "Explain moonstone's blue flash and show me a picture" -> knowledge, both.
- requirements: "I want a silver necklace under $150" -> requirements to record
  the design brief. A short answer such as "18 inches" continues that brief.
- database: "Which metals are listed for rings?" -> database, using live rows;
  never supply a menu from memory. A short metal answer after a database-backed
  metal question also goes to database for an exact live check.
- requirements: "I want a 14K gold solitaire ring under $10" -> requirements
  to record the brief.
- requirements: "I want a gold ring under $10. Can you validate the design?"
  first records the brief; a later complete validation request uses its saved state.
- jewelry_design: "Validate my ring design" with a saved brief/current design
  -> jewelry_design and Validation V2; never search for a finished-ring match.
- jewelry_design: "Generate a 3D preview of a gold sapphire ring" -> jewelry_design.
- jewelry_design: "Is this ring compatible with the 3D generator?" -> jewelry_design,
  using the current design when available; ask for the design details if it is absent.
- A 3D-builder compatibility question is not a catalog-availability question, even
  when it mentions components or a catalog. Do not answer it with a catalog search.
- validation: "How many sapphires are in stock?" -> validation. General product
  search and listed-price questions -> database. "What is sapphire's hardness?"
  -> knowledge, text.
Treat "pic", "photo", "picture", "image", and "show me what it looks like"
as explicit image requests. If they ask only what something looks like, choose
image. For a factual question without a visual request, choose text. Do not
assume they want a picture merely because the subject is visual.

For an explicit focused stock/availability request not parsed by the fast path,
return route="validation" and populate focused_inventory_intent only with
component types, catalog attribute names, and literal values stated in the
customer's current message or confirmed brief. Leave quantity null unless the
customer explicitly stated it, and include the exact short phrase that ties that
quantity to the component in quantity_evidence. If the component or attributes are ambiguous,
leave the intent null so the application asks a focused clarification. Never
invent a catalog synonym, component ID, or quantity.
"""


class FocusedInventoryComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component_type: Literal["stone", "charm"]
    requested_attributes: dict[str, str] = Field(min_length=1, max_length=8)
    quantity: StrictInt | None = Field(default=None, ge=1)
    quantity_evidence: str | None = Field(default=None, min_length=1, max_length=160)


class FocusedInventoryIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    components: list[FocusedInventoryComponent] = Field(min_length=1, max_length=10)


class SupervisorDecision(BaseModel):
    route: Literal["knowledge", "database", "requirements", "jewelry_design", "validation", "clarification"]
    clarification: str | None = None
    response_mode: Literal["text", "image", "both"] | None = "text"
    focused_inventory_intent: FocusedInventoryIntent | None = None


def decide_route(
    question: str,
    current_design: dict[str, Any] | None,
    conversation_history: list[dict[str, str]],
    model: Any | None,
    requirements_brief: dict[str, Any] | None = None,
    specialist_result: dict[str, Any] | None = None,
) -> SupervisorDecision:
    """Use the Supervisor ReAct agent and its system prompt to select a specialist."""
    if model is None:
        raise RuntimeError("A configured model is required for Supervisor routing.")

    context = (
        f"Current customer message:\n{question}"
        f"\nCurrent 3D design state:\n{json.dumps(current_design, ensure_ascii=False, default=str)}"
        f"\nSaved requirements brief:\n{json.dumps(requirements_brief, ensure_ascii=False, default=str)}"
        f"\nMost recent specialist result (if routing after a specialist):\n{json.dumps(specialist_result, ensure_ascii=False, default=str)}"
        f"\nRecent conversation:\n{json.dumps(conversation_history[-12:], ensure_ascii=False, default=str)}"
    )
    response = run_react_agent(
        model=model,
        tools=[],
        system_prompt=SUPERVISOR_SYSTEM_PROMPT,
        user_message=HumanMessage(content=context),
        agent_name="supervisor",
        response_format=SupervisorDecision,
        max_iterations=1,
    )
    decision = response.get("structured_response")
    if isinstance(decision, SupervisorDecision):
        return decision
    return SupervisorDecision.model_validate(decision)
