"""
MCP Tool Server for StudyBuddy AI (Hugging Face Space version).

Exposes RAG functions as MCP tools so an LLM agent can
decide which tool to call based on the user's request.

agent.py talks to this server in-memory (no separate process).
You can also run it on its own over stdio:  python mcp_tools.py

Every tool takes a user_id so each student only sees and changes
their own notes. The agent hides user_id from the LLM and fills it in itself.
Note: never use print() here, it would break the stdio transport. Use logging.
"""

import json
import logging
from fastmcp import FastMCP
from rag_engine import (
    ask_question,
    generate_quiz,
    generate_summary,
    generate_flashcards,
    get_stats,
    clear_database,
)

logger = logging.getLogger("studybuddy.mcp")

mcp = FastMCP(
    "StudyBuddy AI",
    instructions="Study assistant with RAG-powered Q&A, quizzes, summaries and flashcards over a student's own uploaded notes.",
)


@mcp.tool()
def ask(question: str, user_id: str = "anonymous") -> str:
    """Answer a question using the student's uploaded lecture notes.
    Use this when the student asks a factual question about their study material."""
    logger.info("ask user=%s", user_id)
    return json.dumps(ask_question(question, user_id=user_id))


@mcp.tool()
def quiz(topic: str, num_questions: int = 3, user_id: str = "anonymous") -> str:
    """Generate a multiple-choice quiz from the student's uploaded notes.
    Use whenever the student says 'quiz me', 'test me', 'MCQ', or wants practice questions.
    If no specific topic is given, use 'general'. NEVER ask the student to clarify the topic."""
    logger.info("quiz user=%s topic=%s", user_id, topic)
    return json.dumps(generate_quiz(topic, num_questions, user_id=user_id))


@mcp.tool()
def summarize(topic: str, user_id: str = "anonymous") -> str:
    """Summarize the student's uploaded notes. Use when the student asks for a summary,
    overview, revision notes, or 'what is this chapter about'. Use 'general' for the whole chapter."""
    logger.info("summarize user=%s topic=%s", user_id, topic)
    return json.dumps(generate_summary(topic, user_id=user_id))


@mcp.tool()
def flashcards(topic: str, num_cards: int = 5, user_id: str = "anonymous") -> str:
    """Generate flashcards (term and definition pairs) from the student's uploaded notes for revision.
    Use when the student asks for flashcards, key terms, or revision cards. Use 'general' if no topic."""
    logger.info("flashcards user=%s topic=%s", user_id, topic)
    return json.dumps(generate_flashcards(topic, num_cards, user_id=user_id))


@mcp.tool()
def stats(user_id: str = "anonymous") -> str:
    """Get statistics about the student's uploaded notes (how many chunks are stored).
    Use this when the student asks how much content is in their database."""
    logger.info("stats user=%s", user_id)
    return json.dumps(get_stats(user_id=user_id))


@mcp.tool()
def clear(user_id: str = "anonymous") -> str:
    """Delete the student's own uploaded notes (never other students' notes).
    Use this ONLY when the student explicitly asks to clear or delete their notes."""
    logger.info("clear user=%s", user_id)
    return json.dumps(clear_database(user_id=user_id))


if __name__ == "__main__":
    # Logging goes to stderr by default, so it does not mix with the stdio protocol.
    logging.basicConfig(level=logging.INFO)
    mcp.run()
