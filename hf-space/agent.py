"""
Agentic layer for StudyBuddy AI.

The LLM decides which tool to call based on the user's message.
The tools live in the MCP server (mcp_tools.py). We talk to it with the
in-memory fastmcp Client, so no separate process is needed.

Security: the LLM never sees or chooses user_id. We remove it from the
tool schemas we show the LLM, and add the real user_id when calling a tool.
"""

import asyncio
import copy
import json
import logging

from fastmcp import Client
from mcp_tools import mcp
from rag_engine import GROQ_MODEL, _get_client, get_uploaded_sources

logger = logging.getLogger("studybuddy.agent")

SYSTEM_PROMPT = "You are StudyBuddy AI, a helpful study assistant. {files_info}. You answer only from the student's uploaded notes, so ALWAYS call a tool. Questions about 'this CV', 'this document', 'my notes' or 'this topic' refer to the uploaded notes: use 'ask'. For factual questions, use 'ask'. When students want a quiz, use 'quiz'. For database info, use 'stats'. Only use 'clear' if explicitly requested. If the student asks for a quiz without a specific topic, or says 'whole chapter', 'full', 'all' or 'everything', use 'general' as the topic. When generating quizzes, match the style the student asked for: if they say 'theory' give definition/concept questions from the notes, if they say 'practical' or 'scenarios' give applied/real-world scenario questions, if they say 'both' or don't specify give a mix."

_llm_tools = None  # cached tool list for the LLM, built once from the MCP server


def _to_llm_tool(tool) -> dict:
    """Convert one MCP tool into the Groq/OpenAI tool format, without user_id."""
    # Newer MCP SDKs call the field input_schema; older ones call it inputSchema.
    schema = copy.deepcopy(getattr(tool, "input_schema", None) or tool.inputSchema)
    schema.get("properties", {}).pop("user_id", None)
    if "user_id" in schema.get("required", []):
        schema["required"].remove("user_id")
    return {
        "type": "function",
        "function": {"name": tool.name, "description": tool.description or "", "parameters": schema},
    }


async def _list_mcp_tools():
    async with Client(mcp) as client:
        return await client.list_tools()


async def _call_mcp_tool(name: str, args: dict) -> str:
    async with Client(mcp) as client:
        result = await client.call_tool(name, args)
    return result.content[0].text


def get_llm_tools() -> list[dict]:
    """The tool list shown to the LLM. The MCP server is the one source of truth."""
    global _llm_tools
    if _llm_tools is None:
        _llm_tools = [_to_llm_tool(t) for t in asyncio.run(_list_mcp_tools())]
    return _llm_tools


def _run_tool(name: str, args: dict, user_id: str) -> dict:
    """Call an MCP tool. The real user_id always wins over anything the LLM sent."""
    known = {t["function"]["name"] for t in get_llm_tools()}
    if name not in known:
        return {"error": f"Unknown tool: {name}"}
    args = {**args, "user_id": user_id}
    return json.loads(asyncio.run(_call_mcp_tool(name, args)))


def _reply(tool_name: str, data: dict) -> dict:
    return {
        "answer": data.get("answer") or data.get("quiz") or data.get("message") or data.get("error") or str(data),
        "sources": data.get("sources", []),
        "tool_used": tool_name,
    }


def _detect_intent(message: str) -> tuple[str, dict]:
    """Keyword fallback when LLM tool calling fails."""
    lower = message.lower()
    if any(w in lower for w in ["summarize", "summary", "overview", "revision notes", "revise"]):
        return "summarize", {"topic": "general"}
    if any(w in lower for w in ["flashcard", "flash card", "key terms", "definitions"]):
        return "flashcards", {"topic": "general", "num_cards": 5}
    if any(w in lower for w in ["quiz", "test me", "practice"]):
        topic = message.replace("quiz me on", "").replace("quiz me", "").strip() or "general"
        return "quiz", {"topic": topic, "num_questions": 3}
    if any(w in lower for w in ["how many", "stats", "count", "database"]):
        return "stats", {}
    if any(w in lower for w in ["clear", "delete", "remove all"]):
        return "clear", {}
    return "ask", {"question": message}


def _history_to_messages(history: list | None) -> list[dict]:
    """Turn chat history into chat messages.
    Accepts [user, assistant] pairs (what the frontend sends)
    or {"role": ..., "content": ...} dicts (what Gradio sends)."""
    messages = []
    for item in history or []:
        if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
            messages.append({"role": item["role"], "content": str(item.get("content", ""))})
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            messages.append({"role": "user", "content": str(item[0])})
            messages.append({"role": "assistant", "content": str(item[1])})
    return messages


def agent_respond(user_message: str, history: list = None, user_id: str = "anonymous") -> dict:
    uploaded_files = get_uploaded_sources(user_id=user_id)
    files_info = f"Uploaded notes: {', '.join(uploaded_files)}" if uploaded_files else "No notes uploaded yet"

    # Build the conversation first: system prompt, last 6 history messages, new message.
    messages = [{"role": "system", "content": SYSTEM_PROMPT.format(files_info=files_info)}]
    messages += _history_to_messages(history)[-6:]
    messages.append({"role": "user", "content": user_message})

    try:
        response = _get_client().chat.completions.create(
            model=GROQ_MODEL,
            messages=messages,
            tools=get_llm_tools(),
            tool_choice="required",  # always use a tool, so answers come from the notes
            temperature=0.3,
            max_tokens=300,
        )

        msg = response.choices[0].message

        if msg.tool_calls:
            tool_call = msg.tool_calls[0]
            tool_name = tool_call.function.name
            tool_args = json.loads(tool_call.function.arguments or "{}")
            return _reply(tool_name, _run_tool(tool_name, tool_args, user_id=user_id))

        return {
            "answer": msg.content,
            "sources": [],
            "tool_used": None,
        }

    except Exception:
        logger.warning("Tool calling failed, using keyword fallback", exc_info=True)
        tool_name, tool_args = _detect_intent(user_message)
        return _reply(tool_name, _run_tool(tool_name, tool_args, user_id=user_id))
