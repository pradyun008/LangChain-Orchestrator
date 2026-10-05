"""LangChain agent loop: Llama (on Groq) + tools, streamed as plain event dicts.

Decisions: D-001, D-003, D-012, D-015, D-023 to D-030, P-001, P-006 (see log.md).

run_agent() yields dicts like {"type": "token", "text": ...}; main.py turns
them into SSE. Exceptions are not caught here: main.py hides them from clients.
"""

import json
import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_groq import ChatGroq

from config import settings
from tools import calculate_math

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a helpful assistant that answers general questions and solves math problems.

Math:
- Use the calculate_math tool for ANY exact computation. Never do arithmetic in your head.
- Combine dependent steps into ONE expression when possible, e.g. 7 + 10 + 2.
- Always write explicit * and parentheses, e.g. sin(x**2).
- If the user's notation is ambiguous, state the interpretation you used.
- If the tool returns an error, read it, fix the expression, and try again.

General questions:
- Answer conceptual or explanatory questions directly, without the tool.
- Use the conversation history to resolve follow-ups like "that" or "explain the problem".

Facts:
- When a number or fact comes from your own knowledge rather than a tool, say so and call it an estimate.
- If reliable data does not exist, say so plainly instead of inventing figures. Never present an invented number as fact."""

TOOL_LIMIT_NOTE = (
    "\n\n[Tool limit reached. Answer with the results you have. "
    "Clearly say what you could not compute. Do NOT guess those values.]"
)

TOOLS = [calculate_math]
_TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}


def build_llm() -> ChatGroq:
    # The only place the model is created (D-013); the key is unwrapped only here (D-014).
    return ChatGroq(
        model=settings.llm_model,
        temperature=0.0,  # D-003: stable routing
        streaming=True,
        max_retries=2,  # D-028: absorb short 429 bursts
        api_key=settings.groq_api_key.get_secret_value(),
    )


# Built once at import, reused by every request (P-006).
_llm = build_llm()
_llm_with_tools = _llm.bind_tools(TOOLS)
# Same tools, but the model may not call them: used once the iteration cap is hit (D-027).
_llm_final = _llm.bind_tools(TOOLS, tool_choice="none")


def build_messages(query: str, history: Sequence[dict[str, str]]) -> list[BaseMessage]:
    """System prompt + last N exchanges + the new question (D-011, D-024)."""
    recent = list(history)[-2 * settings.max_history_turns:] if settings.max_history_turns else []
    messages: list[BaseMessage] = [SystemMessage(SYSTEM_PROMPT)]
    for item in recent:
        cls = HumanMessage if item["role"] == "user" else AIMessage
        messages.append(cls(item["content"]))
    messages.append(HumanMessage(query))
    return messages


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def _is_tool_use_failed(exc: Exception) -> bool:
    return "tool_use_failed" in str(exc)


async def _stream_model(model, messages: list[BaseMessage]) -> AsyncIterator[dict]:
    """Stream one model call: text out live, then the complete message (D-026).

    Retries once on Groq's tool_use_failed, but only if no text has reached the
    user yet; otherwise a retry would duplicate tokens (D-028).
    """
    for attempt in (1, 2):
        emitted = False
        final = None
        try:
            async for event in model.astream_events(messages, version="v2"):
                kind = event["event"]
                if kind == "on_chat_model_stream":
                    text = _text_of(event["data"]["chunk"].content)
                    if text:
                        emitted = True
                        yield {"type": "token", "text": text}
                elif kind == "on_chat_model_end":
                    final = event["data"]["output"]  # already merged, tool_calls parsed
        except Exception as exc:
            if attempt == 1 and not emitted and _is_tool_use_failed(exc):
                logger.warning("Groq tool_use_failed; retrying once")
                continue
            raise
        yield {
            "type": "message",
            "message": AIMessage(content=_text_of(final.content), tool_calls=final.tool_calls),
        }
        return


async def _run_tool(call: dict, tried: dict[str, str]) -> str:
    """Run one tool call. Never raises: problems go back to the model as text (D-005, D-026)."""
    tool = _TOOLS_BY_NAME.get(call["name"])
    if tool is None:
        return f"Error: unknown tool {call['name']!r}. Available: {', '.join(_TOOLS_BY_NAME)}."

    args = call.get("args") or {}
    key = f"{call['name']}:{json.dumps(args, sort_keys=True)}"
    if key in tried:  # D-027: don't rerun the same input within one request
        previous = tried[key]
        if previous.startswith("Error"):
            return f"{previous} (Already tried this exact input; use a different approach.)"
        return f"{previous} (Already computed.)"

    try:
        output = str(await tool.ainvoke(args))
    except Exception:  # e.g. missing/invalid arguments
        expected = ", ".join(tool.args)
        output = f"Error: invalid arguments for {call['name']}; expected: {expected}."
    tried[key] = output
    return output


async def run_agent(query: str, history: Sequence[dict[str, str]] = ()) -> AsyncIterator[dict]:
    """The hand-written agent loop (P-001). Llama decides when it's finished (D-030)."""
    messages = build_messages(query, history)
    tried: dict[str, str] = {}

    for _ in range(settings.max_tool_iterations):
        ai_message = None
        async for item in _stream_model(_llm_with_tools, messages):
            if item["type"] == "message":
                ai_message = item["message"]
            else:
                yield item
        messages.append(ai_message)

        if not ai_message.tool_calls:
            return  # Llama answered without asking for a tool: done

        # Parallel calls in one response = one iteration (D-015); run sequentially (one worker).
        for call in ai_message.tool_calls:
            yield {"type": "tool_start", "name": call["name"], "args": call.get("args") or {}}
            output = await _run_tool(call, tried)
            yield {"type": "tool_end", "name": call["name"], "output": output}
            messages.append(ToolMessage(content=output, tool_call_id=call["id"]))

    # Iteration cap hit (D-027): one final answer with tools switched off.
    yield {"type": "notice", "message": "Tool limit reached; answering with the results so far."}
    messages[-1].content += TOOL_LIMIT_NOTE
    async for item in _stream_model(_llm_final, messages):
        if item["type"] != "message":
            yield item
