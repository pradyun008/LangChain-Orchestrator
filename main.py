"""FastAPI app: request validation and Server-Sent Events streaming.

Decisions: D-007, D-008, D-011, D-014 #3, D-024, P-005, P-008 (see log.md).
"""

import json
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from config import settings
from orchestrator import run_agent
from tools import start_math_worker, stop_math_worker

logger = logging.getLogger(__name__)

MAX_QUERY_CHARS = 4000
MAX_MESSAGE_CHARS = 4000
MAX_HISTORY_MESSAGES = 100  # payload cap; orchestrator keeps only the last N exchanges


class Message(BaseModel):
    # Only user/assistant: clients can never inject a system message (D-024).
    role: Literal["user", "assistant"]
    content: str = Field(max_length=MAX_MESSAGE_CHARS)


class QueryRequest(BaseModel):
    query: str = Field(max_length=MAX_QUERY_CHARS)
    history: list[Message] = Field(default_factory=list, max_length=MAX_HISTORY_MESSAGES)


@asynccontextmanager
async def lifespan(app: FastAPI):
    start_math_worker()  # load SymPy before the first request (D-020)
    yield
    stop_math_worker()


app = FastAPI(title="LangChain Orchestrator", lifespan=lifespan)


def sse(event: str, data: dict) -> str:
    """One SSE frame with a typed event (P-005)."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def response_streamer(request: Request, payload: QueryRequest):
    agent = run_agent(payload.query, [m.model_dump() for m in payload.history])
    try:
        async for item in agent:
            if await request.is_disconnected():
                logger.info("Client disconnected; stopping stream")
                return
            event = item.pop("type")
            yield sse(event, item)
    except Exception:
        # Full details stay in the server logs; the client gets a generic message (D-014 #3).
        logger.exception("Agent run failed")
        yield sse("error", {"message": "Something went wrong. Please try again."})
    finally:
        await agent.aclose()
    yield sse("done", {})


@app.post("/ask")
async def ask_endpoint(request: Request, payload: QueryRequest):
    if not payload.query.strip():
        raise HTTPException(status_code=400, detail="Query cannot be empty.")
    return StreamingResponse(
        response_streamer(request, payload),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=settings.reload)
