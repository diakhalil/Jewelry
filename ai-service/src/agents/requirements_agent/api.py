"""Stream user-visible graph activity and a final response to the React chat widget."""

import json
from collections.abc import Callable
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..shared.logging import logger, request_log_id
from .legacy_graph import build_graph


class AgentRequest(BaseModel):
    conversation_id: UUID
    message: str = Field(min_length=1, max_length=2000)


def create_router(knowledge: Callable[[str], dict], graph_factory=build_graph) -> APIRouter:
    router = APIRouter()
    graph = None
    active: set[str] = set()

    @router.post("/api/assistant/chat")
    async def chat(request: AgentRequest):
        nonlocal graph
        message = request.message.strip()
        if not message:
            raise HTTPException(422, "Enter a message.")
        thread = str(request.conversation_id)
        if thread in active:
            raise HTTPException(409, "A reply is already in progress for this conversation.")
        if graph is None:
            try:
                graph = graph_factory(knowledge)
            except (KeyError, ValueError) as exc:
                raise HTTPException(503, "Check the Gemini configuration in ai-service/.env.") from exc
        active.add(thread)

        async def stream():
            request_id = str(uuid4())
            request_token = request_log_id.set(request_id)
            outcome = "completed"
            logger.info("event=request.started request=%s route=legacy_assistant conversation=%s", request_id, thread)
            try:
                config = {"configurable": {"thread_id": thread}, "recursion_limit": 28}
                async for mode, data in graph.astream({"message": message}, config, stream_mode=["custom", "updates"]):
                    if mode == "custom":
                        yield json.dumps(data) + "\n"
                    elif "finish" in data:
                        final = data["finish"]
                        yield json.dumps({"type": "result", "answer": final["answer"],
                                          "brief": final["brief"], "sources": final["sources"]}) + "\n"
            except Exception as exc:
                outcome = "failed"
                detail = "The assistant could not finish this turn. Please try again."
                if "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc):
                    detail = "Gemini's free-tier limit was reached. Please retry after your quota refreshes."
                elif isinstance(exc, HTTPException):
                    detail = exc.detail
                logger.error("event=request.failed request=%s error_type=%s", request_id, type(exc).__name__)
                yield json.dumps({"type": "error", "message": detail}) + "\n"
            finally:
                active.discard(thread)
                logger.info("event=request.finished request=%s route=legacy_assistant outcome=%s", request_id, outcome)
                request_log_id.reset(request_token)

        return StreamingResponse(stream(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return router
