"""MemoryRepository — таблицы ``agent_memories``, ``memories_fts``, ``agent_sessions`` (Трек B1).

Методы: add_memory, touch_session, get_session, save_session_summary,
list_sessions, recall_memories, list_memories, forget_memory, cleanup_expired_memories.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from kb_agent.storage.db import Database


def _escape_like(value: str) -> str:
    """Экранирует спецсимволы LIKE в порядке: \\ → \\\\, % → \\%, _ → \\_."""
    value = value.replace("\\", "\\\\")
    value = value.replace("%", "\\%")
    value = value.replace("_", "\\_")
    return value


class MemoryRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ----------------------------------------------------------------- add
    def add_memory(
        self,
        content: str,
        tags: str = "",
        importance: int = 3,
        session_id: str | None = None,
        source: str = "agent",
        ttl_days: int | None = None,
        *,
        embedding_blob: bytes | None = None,
        embedding_model: str | None = None,
        namespace: str = "default",
        agent_id: str | None = None,
        source_note_ids: list[str] | None = None,
    ) -> str:
        """Сохраняет факт в agent_memories (+ memories_fts). Возвращает memory_id.

        Парные записи (agent_memories + memories_fts) выполняются в одной
        транзакции для атомарности.
        """
        import json as _json

        memory_id = uuid.uuid4().hex
        expires_at = None
        if ttl_days and ttl_days > 0:
            expires_at = (datetime.now(timezone.utc) + timedelta(days=ttl_days)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        importance = max(1, min(5, importance))
        source_note_ids_json = (
            _json.dumps(source_note_ids, ensure_ascii=False) if source_note_ids else None
        )
        with self.db.transaction() as tx:
            tx.execute(
                """
                INSERT INTO agent_memories
                    (memory_id, content, tags, importance, session_id, source, ttl_days, expires_at,
                     embedding_blob, embedding_model, namespace, agent_id, source_note_ids)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    content,
                    tags,
                    importance,
                    session_id,
                    source,
                    ttl_days,
                    expires_at,
                    embedding_blob,
                    embedding_model,
                    namespace,
                    agent_id,
                    source_note_ids_json,
                ),
            )
            tx.execute(
                "INSERT INTO memories_fts (memory_id, content, tags) VALUES (?, ?, ?)",
                (memory_id, content, tags),
            )
        if session_id:
            self.touch_session(session_id)
        return memory_id

    def update_memory_embedding(
        self, memory_id: str, embedding_blob: bytes
    ) -> None:
        """Обновляет embedding_blob существующей записи памяти на месте (без новой строки)."""
        conn = self.db.connect()
        conn.execute(
            "UPDATE agent_memories SET embedding_blob = ? WHERE memory_id = ?",
            (embedding_blob, memory_id),
        )
        conn.commit()

    # ------------------------------------------------------------ session
    def touch_session(self, session_id: str) -> None:
        """Создаёт/обновляет метаданные сессии агента."""
        conn = self.db.connect()
        conn.execute(
            """
            INSERT INTO agent_sessions (session_id, started_at, last_seen_at, message_count)
            VALUES (?, datetime('now'), datetime('now'), 1)
            ON CONFLICT(session_id) DO UPDATE SET
                last_seen_at = datetime('now'),
                message_count = message_count + 1
            """,
            (session_id,),
        )
        conn.commit()

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        """Метаданные сессии агента или None."""
        conn = self.db.connect()
        row = conn.execute(
            "SELECT * FROM agent_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return dict(row) if row else None

    def save_session_summary(self, session_id: str, summary: str) -> None:
        """Сохраняет суммаризацию сессии (создаёт сессию при необходимости)."""
        conn = self.db.connect()
        conn.execute(
            """
            INSERT INTO agent_sessions (session_id, started_at, last_seen_at, message_count, summary)
            VALUES (?, datetime('now'), datetime('now'), 0, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                last_seen_at = datetime('now'),
                summary = excluded.summary
            """,
            (session_id, summary),
        )
        conn.execute(
            "UPDATE agent_sessions SET summarized_count = message_count WHERE session_id = ?",
            (session_id,),
        )
        conn.commit()

    # -------------------------------------------------------- list sessions
    def list_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        """Все сессии агента (недавние первыми)."""
        conn = self.db.connect()
        rows = conn.execute(
            "SELECT * FROM agent_sessions ORDER BY last_seen_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    # -------------------------------------------------------- recall
    def recall_memories(
        self,
        query: str,
        session_id: str | None = None,
        limit: int = 5,
        min_importance: int = 1,
        namespace: str = "default",
        include_shared: bool = True,
        agent_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Возвращает релевантные воспоминания (FTS по content/tags, затем LIKE-fallback).

        По умолчанию ищет только в указанном ``namespace``. Если
        ``include_shared=True``, также включает записи из ``namespace='default'``
        (общая память всех агентов).
        """
        conn = self.db.connect()

        rows: list[sqlite3.Row] = []
        words = [w for w in query.split() if len(w) > 2]

        # Набор допустимых namespace для фильтрации.
        namespaces: list[str] = [namespace]
        if include_shared and namespace != "default":
            namespaces.append("default")
        ns_placeholders = ",".join("?" for _ in namespaces)

        if words:
            # Экранируем двойные кавычки для FTS MATCH (иначе слово со " ломает запрос).
            match_query = " ".join(f'"{w.replace(chr(34), chr(34) + chr(34))}"' for w in words)
            sql = f"""
                SELECT m.* FROM memories_fts f
                JOIN agent_memories m ON m.memory_id = f.memory_id
                WHERE f MATCH ?
                  AND (m.expires_at IS NULL OR m.expires_at > datetime('now'))
                  AND m.importance >= ?
                  AND m.namespace IN ({ns_placeholders})
            """
            params: list = [match_query, min_importance, *namespaces]
            if session_id:
                sql += " AND m.session_id = ?"
                params.append(session_id)
            sql += " ORDER BY m.importance DESC, m.created_at DESC LIMIT ?"
            params.append(limit)
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                rows = []

        if not rows:
            conditions = [
                "(expires_at IS NULL OR expires_at > datetime('now'))",
                f"namespace IN ({ns_placeholders})",
            ]
            params2: list = [*namespaces]
            if words:
                like_parts = []
                for w in words:
                    esc = _escape_like(w)
                    like_parts.append("(content LIKE ? OR tags LIKE ?)")
                    params2.extend([f"%{esc}%", f"%{esc}%"])
                conditions.append("(" + " OR ".join(like_parts) + ")")
            if session_id:
                conditions.append("session_id = ?")
                params2.append(session_id)
            conditions.append("importance >= ?")
            params2.append(min_importance)
            params2.append(limit)
            sql = (
                "SELECT * FROM agent_memories WHERE "
                + " AND ".join(conditions)
                + " ORDER BY importance DESC, created_at DESC LIMIT ?"
            )
            rows = conn.execute(sql, params2).fetchall()

        return [dict(row) for row in rows]

    # -------------------------------------------------------- list
    def list_memories(
        self,
        session_id: str | None = None,
        limit: int = 20,
        namespace: str = "default",
    ) -> list[dict[str, Any]]:
        """Список воспоминаний (опционально фильтр по сессии и namespace)."""
        conn = self.db.connect()
        if session_id:
            rows = conn.execute(
                """
                SELECT * FROM agent_memories
                WHERE session_id = ?
                AND namespace = ?
                AND (expires_at IS NULL OR expires_at > datetime('now'))
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (session_id, namespace, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM agent_memories
                WHERE namespace = ?
                AND (expires_at IS NULL OR expires_at > datetime('now'))
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (namespace, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    # -------------------------------------------------------- forget
    def forget_memory(self, memory_id: str) -> bool:
        """Удаляет воспоминание по memory_id. Возвращает True если было удалено."""
        with self.db.transaction() as tx:
            cur = tx.execute("DELETE FROM agent_memories WHERE memory_id = ?", (memory_id,))
            tx.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
        return cur.rowcount > 0

    # ------------------------------------------------- cleanup expired
    def cleanup_expired_memories(self) -> int:
        """Удаляет истёкшие воспоминания. Возвращает число удалённых."""
        with self.db.transaction() as tx:
            cur = tx.execute(
                "DELETE FROM agent_memories WHERE expires_at IS NOT NULL AND expires_at <= datetime('now')"
            )
            tx.execute(
                "DELETE FROM memories_fts WHERE memory_id NOT IN (SELECT memory_id FROM agent_memories)"
            )
        return cur.rowcount
