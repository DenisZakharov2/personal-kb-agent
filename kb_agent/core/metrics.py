"""Метрики состояния базы знаний (P4-optional observability)."""

from __future__ import annotations

from kb_agent.storage.state import StateManager


def get_metrics(state: StateManager) -> dict:
    """Снимок метрик: очередь, заметки, embeddings, память, LLM-латентность."""
    conn = state.connect()

    def _count(sql: str, params: tuple = ()) -> int:
        row = conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0

    queue_by_state = {
        str(row["state"]): int(row["n"])
        for row in conn.execute(
            "SELECT state, COUNT(*) AS n FROM raw_queue GROUP BY state"
        ).fetchall()
    }
    notes_total = _count("SELECT COUNT(*) FROM notes")
    embeddings_indexed = _count("SELECT COUNT(*) FROM note_embeddings")
    latency_row = conn.execute(
        "SELECT AVG(latency_ms) AS avg_latency FROM generation_log"
    ).fetchone()
    feedback_row = conn.execute(
        "SELECT AVG(score) AS avg_score FROM feedback WHERE score BETWEEN 1 AND 5"
    ).fetchone()
    return {
        "notes_total": notes_total,
        "notes_archived": _count("SELECT COUNT(*) FROM notes WHERE COALESCE(is_archived, 0) = 1"),
        "queue_by_state": queue_by_state,
        "queue_new": queue_by_state.get("new", 0),
        "embeddings_indexed": embeddings_indexed,
        "embeddings_coverage": (round(embeddings_indexed / notes_total, 4) if notes_total else 0.0),
        "memories_total": _count("SELECT COUNT(*) FROM agent_memories"),
        "sessions_total": _count("SELECT COUNT(*) FROM agent_sessions"),
        "feedback_avg": (
            round(float(feedback_row["avg_score"]), 4)
            if feedback_row and feedback_row["avg_score"] is not None
            else None
        ),
        "llm_latency_ms_avg": (
            round(float(latency_row["avg_latency"]), 2)
            if latency_row and latency_row["avg_latency"] is not None
            else None
        ),
        "digests_total": _count("SELECT COUNT(*) FROM digests"),
        "entities_total": _count("SELECT COUNT(*) FROM entities"),
    }
