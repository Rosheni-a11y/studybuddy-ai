"""
Small test for the MCP server and per-user data.

Run from this folder:  python test_mcp_tools.py
It uses a temporary ChromaDB folder, so your real chroma_db/ is never touched,
and it does not call Groq, so no API key is needed.
"""

import asyncio
import json
import tempfile

import rag_engine

TMP_DIR = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
rag_engine.CHROMA_PATH = TMP_DIR.name  # must be set before the vectorstore is created

from langchain_core.documents import Document
from fastmcp import Client
from mcp_tools import mcp
import agent


def add_chunks(user_id: str, n: int):
    docs = [Document(page_content=f"{user_id} note {i}", metadata={"user_id": user_id, "page": i}) for i in range(n)]
    rag_engine._get_vectorstore().add_documents(docs)


async def call(client, name, args):
    result = await client.call_tool(name, args)
    return json.loads(result.content[0].text)


async def main():
    add_chunks("alice", 3)
    add_chunks("bob", 2)

    async with Client(mcp) as client:
        tools = {t.name for t in await client.list_tools()}
        print("MCP tools:", sorted(tools))
        assert {"ask", "quiz", "stats", "clear"} <= tools

        a = await call(client, "stats", {"user_id": "alice"})
        b = await call(client, "stats", {"user_id": "bob"})
        print("stats alice:", a["total_chunks"], "| stats bob:", b["total_chunks"])
        assert a["total_chunks"] == 3 and b["total_chunks"] == 2

        anon = await call(client, "clear", {"user_id": "anonymous"})
        print("clear anonymous:", anon["message"])

        cleared = await call(client, "clear", {"user_id": "alice"})
        print("clear alice:", cleared["message"])

        a = await call(client, "stats", {"user_id": "alice"})
        b = await call(client, "stats", {"user_id": "bob"})
        print("after clear -> alice:", a["total_chunks"], "| bob:", b["total_chunks"])
        assert a["total_chunks"] == 0, "alice should have no chunks left"
        assert b["total_chunks"] == 2, "bob's chunks must survive alice's clear"


asyncio.run(main())

# The agent must hide user_id from the LLM...
for tool in agent.get_llm_tools():
    params = tool["function"]["parameters"]
    assert "user_id" not in params.get("properties", {}), tool["function"]["name"]
    assert "user_id" not in params.get("required", []), tool["function"]["name"]
print("LLM tool schemas (user_id hidden):", [t["function"]["name"] for t in agent.get_llm_tools()])

# ...and the real user_id must win even if the LLM tries to send one.
data = agent._run_tool("stats", {"user_id": "alice"}, user_id="bob")
print("LLM sent user_id=alice, request is bob ->", data["total_chunks"], "chunks")
assert data["total_chunks"] == 2

# clear_database refuses an empty user_id.
assert "error" in rag_engine.clear_database("")
print("clear_database('') refused")

print("ALL TESTS PASSED")
