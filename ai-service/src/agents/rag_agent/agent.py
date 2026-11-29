"""Call the dedicated jewelry RAG HTTP service as a LangGraph specialist."""

from __future__ import annotations

import json
import logging
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


logger = logging.getLogger("shecraft.agent.rag")
DEFAULT_RAG_SERVICE_URL = "http://127.0.0.1:8000"


def retrieve_and_answer(
    question: str,
    response_mode: str,
    request_id: str,
    *,
    timeout: float = 40.0,
) -> dict:
    """Ask the RAG service for a grounded response and its text/image sources."""
    base_url = os.getenv("RAG_SERVICE_URL", DEFAULT_RAG_SERVICE_URL).rstrip("/")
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
    return {
        "answer": answer.strip(),
        "sources": sources,
        "response_mode": result.get("response_mode", response_mode),
        "retrieval": result.get("retrieval", {}),
    }
