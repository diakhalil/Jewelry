"""Call the dedicated jewelry RAG HTTP service as a LangGraph specialist."""

from __future__ import annotations

import json
import logging
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from typing import Any, Literal

from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from ..shared.logging import demo
from ..shared.react import run_react_agent


logger = logging.getLogger("shecraft.agent.rag")
DEFAULT_RAG_SERVICE_URL = "http://127.0.0.1:8000"
DEFAULT_RAG_SERVICE_TIMEOUT_SECONDS = 240.0


class RAGToolInput(BaseModel):
    question: str = Field(description="The customer's jewelry knowledge question to send to RAG.")


class RAGAgentResult(BaseModel):
    answer: str = Field(description="The grounded answer returned by the jewelry RAG service, preserving its citations.")
    sources: list[dict[str, Any]] = Field(default_factory=list)
    response_mode: Literal["text", "image", "both"]
    retrieval: dict[str, Any] = Field(default_factory=dict)


def retrieve_and_answer(
    question: str,
    response_mode: str,
    request_id: str,
    *,
    timeout: float | None = None,
) -> dict:
    """Ask the RAG service for a grounded response and its text/image sources."""
    base_url = os.getenv("RAG_SERVICE_URL", DEFAULT_RAG_SERVICE_URL).rstrip("/")
    if timeout is None:
        try:
            timeout = float(os.getenv(
                "RAG_SERVICE_TIMEOUT_SECONDS",
                str(DEFAULT_RAG_SERVICE_TIMEOUT_SECONDS),
            ))
        except ValueError:
            timeout = DEFAULT_RAG_SERVICE_TIMEOUT_SECONDS
        timeout = min(max(timeout, 1.0), 600.0)
    payload = json.dumps({
        "message": question,
        "response_mode": response_mode,
    }).encode("utf-8")
    request = Request(
        f"{base_url}/api/chat",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Request-ID": request_id,
        },
        method="POST",
    )
    logger.info("request=%s step=rag_agent.started mode=%s", request_id, response_mode)
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        logger.warning("request=%s step=rag_agent.failed status=%s", request_id, exc.code)
        raise RuntimeError(f"RAG service returned HTTP {exc.code}.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        logger.warning("request=%s step=rag_agent.unavailable reason=%s", request_id, type(exc).__name__)
        raise RuntimeError("The RAG service is unavailable. Check RAG_SERVICE_URL and start the RAG API.") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("request=%s step=rag_agent.invalid_response", request_id)
        raise RuntimeError("The RAG service returned an invalid response.") from exc

    answer = result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("The RAG service returned an empty answer.")
    sources = result.get("sources")
    if not isinstance(sources, list):
        sources = []
    logger.info("request=%s step=rag_agent.completed sources=%s", request_id, len(sources))
    retrieval = result.get("retrieval") or {}
    hits = ", ".join(
        f"{source.get('label')} {source.get('file_name')} p.{source.get('page_number')} score={source.get('score')}"
        for source in sources[:3] if isinstance(source, dict)
    )
    demo("RAG", "vector search in Qdrant: method=%s embedding=%s -> %s hits [%s]",
         retrieval.get("text_method") or retrieval.get("image_method") or "local",
         retrieval.get("embedding_model", "-"), len(sources), hits)
    return {
        "answer": answer.strip(),
        "sources": sources,
        "response_mode": result.get("response_mode", response_mode),
        "retrieval": result.get("retrieval", {}),
    }


def answer_with_react(
    question: str,
    response_mode: str,
    request_id: str,
    model: Any,
) -> dict[str, Any]:
    """Use the shared ReAct runtime to call RAG and return its validated result."""

    def retrieve_tool(question: str) -> dict[str, Any]:
        """Retrieve jewelry guide evidence and return the service's cited answer."""
        return retrieve_and_answer(question, response_mode, request_id)

    rag_tool = StructuredTool.from_function(
        func=retrieve_tool,
        name="retrieve_jewelry_guides",
        description=(
            "Search the approved jewelry PDF knowledge base and return a grounded answer, "
            "citations, and requested image sources. Use this for the customer's knowledge question."
        ),
        args_schema=RAGToolInput,
    )
    system_prompt = (
        "You are SheCraft's jewelry knowledge ReAct agent. Call retrieve_jewelry_guides once with "
        "the customer's question. Use only that tool result. Preserve its answer and citation labels "
        "exactly; do not add facts, sources, or citations. Return the tool result in the Pydantic schema."
    )
    result = run_react_agent(
        model=model,
        tools=[rag_tool],
        system_prompt=system_prompt,
        user_message=HumanMessage(content=f"Requested response mode: {response_mode}\nQuestion: {question}"),
        agent_name="rag",
        response_format=RAGAgentResult,
        max_iterations=2,
    )
    messages = result.get("messages", [])
    if not any(isinstance(message, ToolMessage) and message.name == "retrieve_jewelry_guides" for message in messages):
        raise RuntimeError("RAG ReAct agent did not call the jewelry knowledge retrieval tool.")
    output = result.get("structured_response")
    if isinstance(output, dict):
        output = RAGAgentResult.model_validate(output)
    if not isinstance(output, RAGAgentResult):
        raise RuntimeError("RAG ReAct agent did not return a structured answer.")
    return output.model_dump()
