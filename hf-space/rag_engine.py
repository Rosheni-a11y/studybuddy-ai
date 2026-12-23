import os
from dotenv import load_dotenv

load_dotenv()

from langchain_community.document_loaders import PyPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_chroma import Chroma
from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
from langchain_core.embeddings import Embeddings
from groq import Groq

CHROMA_PATH = "./chroma_db"

# One place for the Groq model name. Override it with the GROQ_MODEL env variable.
GROQ_MODEL = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")

# Cap on answer length. Groq's free tier allows ~1000 output tokens per minute
# for this model, and each chat message also spends up to 300 on picking a tool.
MAX_TOKENS = int(os.getenv("GROQ_MAX_TOKENS", "600"))


class ChromaDefaultEmbeddings(Embeddings):
    def __init__(self):
        self._ef = DefaultEmbeddingFunction()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._ef(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._ef([text])[0]


_embeddings = None
_vectorstore = None
_client = None


def _get_embeddings():
    global _embeddings
    if _embeddings is None:
        _embeddings = ChromaDefaultEmbeddings()
    return _embeddings


def _get_vectorstore():
    global _vectorstore
    if _vectorstore is None:
        _vectorstore = Chroma(
            collection_name="study_notes",
            embedding_function=_get_embeddings(),
            persist_directory=CHROMA_PATH,
        )
    return _vectorstore


def _get_client():
    global _client
    if _client is None:
        _client = Groq(api_key=os.getenv("GROQ_API_KEY"))
    return _client


def upload_pdf(file_path: str, original_filename: str | None = None, user_id: str = "anonymous") -> dict:
    loader = PyPDFLoader(file_path)
    pages = loader.load()

    if not pages:
        return {"error": "Couldn't read any text from this PDF"}

    splitter = RecursiveCharacterTextSplitter(
        # 1000 characters keeps a heading together with its details (e.g. a project and its description).
        chunk_size=1000,
        chunk_overlap=100,
        separators=["\n\n", "\n", ". ", " ", ""],
    )
    chunks = splitter.split_documents(pages)

    filename = original_filename or os.path.basename(file_path)
    for chunk in chunks:
        chunk.metadata["source_file"] = filename
        chunk.metadata["user_id"] = user_id

    # Re-uploading the same file replaces its old chunks instead of storing duplicate copies.
    store = _get_vectorstore()
    old_ids = store._collection.get(where={"$and": [{"user_id": user_id}, {"source_file": filename}]})["ids"]
    if old_ids:
        store._collection.delete(ids=old_ids)
    store.add_documents(chunks)

    return {
        "filename": filename,
        "pages": len(pages),
        "chunks": len(chunks),
        "message": f"Successfully processed {filename}: {len(pages)} pages -> {len(chunks)} chunks",
    }


# Notes with this many chunks or fewer (e.g. a CV, ~12,000 characters) are sent to the LLM whole.
# The small built-in embedding model can't rank chunks of a short document reliably.
SMALL_NOTES_CHUNKS = 12


def _pick_k(k: int, user_id: str) -> int:
    """How many chunks to fetch: all of them for small notes, otherwise the top k."""
    total = get_stats(user_id)["total_chunks"]
    return max(1, total) if total <= SMALL_NOTES_CHUNKS else k


def ask_question(question: str, user_id: str = "anonymous") -> dict:
    # Only search this user's chunks ("anonymous" is treated as its own user).
    results = _get_vectorstore().similarity_search_with_score(question, k=_pick_k(6, user_id), filter={"user_id": user_id})

    if not results:
        return {
            "answer": "I couldn't find anything relevant in your notes. Try uploading more documents!",
            "sources": [],
        }

    context_parts = []
    sources = []

    for doc, score in results:
        context_parts.append(doc.page_content)
        sources.append({
            "text": doc.page_content[:200],
            "source_file": doc.metadata.get("source_file", "unknown"),
            "page": doc.metadata.get("page", 0),
            "relevance": round(1 / (1 + score), 2),
        })

    context = "\n\n---\n\n".join(context_parts)

    prompt = f"""You are a helpful study assistant. Match your explanation style to how the student asks — if they say 'explain simply' or 'like a kid', use very simple language; if they say 'in detail', give thorough explanations. Answer the student's question using ONLY the notes provided below.
If the answer is not in the notes, say "I don't see that in your notes."

NOTES:
{context}

QUESTION: {question}

ANSWER:"""

    response = _get_client().chat.completions.create(
        model=GROQ_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.3,
        max_tokens=MAX_TOKENS,
    )

    answer = response.choices[0].message.content

    return {
        "answer": answer,
        "sources": sources[:4],
    }


def _search_notes(topic: str, k: int, user_id: str) -> list:
    return _get_vectorstore().similarity_search(topic, k=_pick_k(k, user_id), filter={"user_id": user_id})


def generate_quiz(topic: str, num_questions: int = 3, user_id: str = "anonymous") -> dict:
    """Make a multiple-choice quiz from this user's notes. Shared by agent.py and mcp_tools.py."""
    docs = _search_notes(topic, 6, user_id)
    if not docs:
        return {"error": "No notes found on this topic. Upload a PDF first."}

    context = "\n\n".join(doc.page_content for doc in docs)

    response = _get_client().chat.completions.create(
        model=GROQ_MODEL,
        messages=[{"role": "user", "content": f"""Create {num_questions} multiple-choice questions based on these notes.

NOTES:
{context}

Format each question as:
Q1: [question]
A) [option]
B) [option]
C) [option]
D) [option]
Answer: [letter]

Make questions test understanding, not just memorization."""}],
        temperature=0.7,
        max_tokens=MAX_TOKENS,
    )

    return {
        "topic": topic,
        "quiz": response.choices[0].message.content,
        "sources": [{"page": doc.metadata.get("page", 0)} for doc in docs[:3]],
    }


def generate_summary(topic: str, user_id: str = "anonymous") -> dict:
    """Summarize this user's notes into revision notes."""
    docs = _search_notes(topic, 8, user_id)
    if not docs:
        return {"error": "No notes found to summarize."}

    context = "\n\n".join(doc.page_content for doc in docs)

    response = _get_client().chat.completions.create(
        model=GROQ_MODEL,
        messages=[{"role": "user", "content": f"""Summarize the following lecture notes into clear, organized revision notes.
Use headings, bullet points, and highlight key concepts.

NOTES:
{context}

SUMMARY:"""}],
        temperature=0.3,
        max_tokens=MAX_TOKENS,
    )

    return {
        "answer": response.choices[0].message.content,
        "topic": topic,
    }


def generate_flashcards(topic: str, num_cards: int = 5, user_id: str = "anonymous") -> dict:
    """Make term/definition flashcards from this user's notes."""
    docs = _search_notes(topic, 6, user_id)
    if not docs:
        return {"error": "No notes found for flashcards."}

    context = "\n\n".join(doc.page_content for doc in docs)

    response = _get_client().chat.completions.create(
        model=GROQ_MODEL,
        messages=[{"role": "user", "content": f"""Create {num_cards} flashcards from these lecture notes.

NOTES:
{context}

Format each flashcard as:
📌 Term: [term or concept]
💡 Definition: [clear, concise definition]

Make them useful for quick revision."""}],
        temperature=0.4,
        max_tokens=MAX_TOKENS,
    )

    return {
        "answer": response.choices[0].message.content,
        "topic": topic,
    }


def get_stats(user_id: str = "anonymous") -> dict:
    result = _get_vectorstore()._collection.get(where={"user_id": user_id})
    total_chunks = len(result["ids"])

    return {
        "total_chunks": total_chunks,
        "message": f"You have {total_chunks} note chunks stored in the database.",
    }


def clear_database(user_id: str) -> dict:
    """Delete ONLY the given user's chunks. user_id is required on purpose:
    there is no way to wipe every user's notes from here."""
    if not user_id:
        return {"error": "A user_id is required to clear notes."}

    ids = _get_vectorstore()._collection.get(where={"user_id": user_id})["ids"]
    if not ids:
        return {"message": "You have no notes to clear."}

    _get_vectorstore()._collection.delete(ids=ids)

    return {
        "deleted": len(ids),
        "message": f"Cleared {len(ids)} of your chunks from the database.",
    }


def get_uploaded_sources(user_id: str = "anonymous") -> list:
    """Names of the PDFs this user has uploaded."""
    result = _get_vectorstore()._collection.get(where={"user_id": user_id}, include=["metadatas"])
    return sorted({meta["source_file"] for meta in result.get("metadatas") or [] if meta and "source_file" in meta})
