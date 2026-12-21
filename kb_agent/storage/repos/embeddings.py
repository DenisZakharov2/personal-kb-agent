"""EmbeddingRepository — таблицы ``note_embeddings`` и ``note_chunks`` (Трек B1/B3).

Методы: save/get/list/delete_embedding, semantic_search.
В Трeке B3 добавляется хранение ``embedding_blob`` (BLOB) и таблица ``note_chunks``.
"""

from __future__ import annotations

import json
import math
from typing import Any

from kb_agent.storage.db import Database


class EmbeddingRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ---------------------------------------------------------------- save
    def save_embedding(
        self,
        note_id: str,
        embedding: list[float],
        model: str,
        dimension: int,
    ) -> None:
        """Сохраняет или обновляет эмбеддинг заметки (JSON в колонке embedding)."""
        conn = self.db.connect()
        embedding_json = json.dumps(embedding)
        conn.execute(
            """
            INSERT INTO note_embeddings (note_id, embedding, model, dimension, updated_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            ON CONFLICT(note_id) DO UPDATE SET
                embedding = excluded.embedding,
                model = excluded.model,
                dimension = excluded.dimension,
                updated_at = datetime('now')
            """,
            (note_id, embedding_json, model, dimension),
        )
        conn.commit()

    # ---------------------------------------------------------------- get
    def get_embedding(self, note_id: str) -> list[float] | None:
        conn = self.db.connect()
        row = conn.execute(
            "SELECT embedding FROM note_embeddings WHERE note_id = ?",
            (note_id,),
        ).fetchone()
        if row is None:
            return None
        return cast_list(json.loads(row["embedding"]))

    # --------------------------------------------------------------- list
    def list_embeddings(
        self,
        limit: int = 1000,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        conn = self.db.connect()
        rows = conn.execute(
            """
            SELECT note_id, embedding, model, dimension, created_at, updated_at
            FROM note_embeddings
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------- delete
    def delete_embedding(self, note_id: str) -> bool:
        conn = self.db.connect()
        cur = conn.execute("DELETE FROM note_embeddings WHERE note_id = ?", (note_id,))
        conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------- semantic search
    def semantic_search(
        self,
        query_embedding: list[float],
        limit: int = 10,
        min_similarity: float = 0.0,
        include_archived: bool = False,
        include_private: bool = True,
    ) -> list[dict[str, Any]]:
        """Семантический поиск заметок по косинусному сходству эмбеддингов.

        Двухфазная выборка: сначала читаем только векторы (без n.content),
        отбираем top-K note_id, и только затем подгружаем полный текст.
        """
        conn = self.db.connect()

        conditions: list[str] = []
        params: list[object] = []
        if not include_archived:
            conditions.append("(n.is_archived = 0 OR n.is_archived IS NULL)")
        if not include_private:
            conditions.append("(n.is_private = 0 OR n.is_private IS NULL)")
        where_clause = ""
        if conditions:
            where_clause = "WHERE " + " AND ".join(conditions)

        emb_rows = conn.execute(
            f"""
            SELECT e.note_id, e.embedding, e.model
            FROM note_embeddings e
            JOIN notes n ON n.note_id = e.note_id
            {where_clause}
            """,
            params,
        ).fetchall()
        if not emb_rows or limit <= 0:
            return []

        na = math.sqrt(sum(x * x for x in query_embedding))
        if na == 0.0:
            return []

        scored: list[tuple[float, str, str]] = []
        for row in emb_rows:
            stored = json.loads(row["embedding"])
            nb = math.sqrt(sum(y * y for y in stored))
            if nb == 0.0:
                sim = 0.0
            else:
                dot = sum(x * y for x, y in zip(query_embedding, stored))
                sim = dot / (na * nb)
            if sim < min_similarity:
                continue
            scored.append((sim, str(row["note_id"]), str(row["model"] or "")))

        if not scored:
            return []

        scored.sort(key=lambda item: item[0], reverse=True)
        top_scored = scored[:limit]
        top_ids = [note_id for _, note_id, _ in top_scored]
        placeholders = ",".join("?" for _ in top_ids)
        note_rows = conn.execute(
            f"""
            SELECT note_id, title, tags, topic, source_id,
                   canonical_url, file_path, content,
                   key_claims, confidence
            FROM notes
            WHERE note_id IN ({placeholders})
            """,
            top_ids,
        ).fetchall()
        notes_by_id = {str(r["note_id"]): r for r in note_rows}

        top: list[dict[str, Any]] = []
        for sim, note_id, model_name in top_scored:
            note_row = notes_by_id.get(note_id)
            if note_row is None:
                continue
            top.append(
                {
                    "note_id": note_row["note_id"],
                    "title": note_row["title"],
                    "tags": note_row["tags"],
                    "topic": note_row["topic"],
                    "content": note_row["content"],
                    "similarity": round(sim, 4),
                    "source_id": note_row["source_id"],
                    "canonical_url": note_row["canonical_url"],
                    "file_path": note_row["file_path"],
                    "model": model_name,
                    "key_claims": note_row["key_claims"],
                    "confidence": note_row["confidence"],
                }
            )
        for item in top:
            item["entities"] = [
                e["name"] for e in self._get_note_facts(str(item["note_id"]))["entities"]
            ]
        return top

    # ------------------------------------------------------------------
    def _get_note_facts(self, note_id: str) -> dict[str, Any]:
        """Вспомогательный вызов graph-репозитория (циклический импорт избегаем локально)."""
        from kb_agent.storage.repos.graph import GraphRepository

        graph = GraphRepository(self.db)
        return graph.get_note_facts(note_id)


def cast_list(value: object) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        return None
    return [float(x) for x in value]
