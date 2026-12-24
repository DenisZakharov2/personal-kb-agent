"""EmbeddingRepository — таблицы ``note_embeddings`` и ``note_chunks`` (Трек B1/B3).

Методы: save/get/list/delete_embedding, save/get/delete_note_chunks, semantic_search.
В Трек B3 добавляется хранение ``embedding_blob`` (BLOB) и таблица ``note_chunks``
с быстрым векторным поиском (numpy или fallback array('f')).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from kb_agent.storage.db import Database
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.vector_math import cosine_scores_matrix, pack_vector

logger = setup_logger("kb_agent.storage.repos.embeddings")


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
        """Сохраняет или обновляет эмбеддинг заметки.

        Пишет и JSON (для обратной совместимости с legacy-кодом), и
        ``embedding_blob`` (L2-нормализованный float32 BLOB для быстрого поиска).
        """
        conn = self.db.connect()
        embedding_json = json.dumps(embedding)
        embedding_blob = pack_vector(embedding)
        conn.execute(
            """
            INSERT INTO note_embeddings (note_id, embedding, model, dimension, embedding_blob, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(note_id) DO UPDATE SET
                embedding = excluded.embedding,
                model = excluded.model,
                dimension = excluded.dimension,
                embedding_blob = excluded.embedding_blob,
                updated_at = datetime('now')
            """,
            (note_id, embedding_json, model, dimension, embedding_blob),
        )
        conn.commit()

    # ---------------------------------------------------------------- get
    def get_embedding(self, note_id: str) -> list[float] | None:
        """Возвращает эмбеддинг заметки.

        Читает исходный (не-нормализованный) вектор из JSON-колонки
        ``embedding`` для обратной совместимости. Для быстрого семантического
        поиска используется ``embedding_blob`` (см. ``semantic_search``).
        """
        conn = self.db.connect()
        row = conn.execute(
            "SELECT embedding FROM note_embeddings WHERE note_id = ?",
            (note_id,),
        ).fetchone()
        if row is None:
            return None
        json_val = row["embedding"]
        if json_val is not None:
            return cast_list(json.loads(json_val))
        return None

    # --------------------------------------------------------------- list
    def list_embeddings(
        self,
        limit: int = 1000,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        conn = self.db.connect()
        rows = conn.execute(
            """
            SELECT note_id, embedding, model, dimension, embedding_blob, created_at, updated_at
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

    # --------------------------------------------------- note_chunks save
    def save_note_chunks(
        self,
        note_id: str,
        chunks: list[tuple[int, str, bytes, str, int, int, int]],
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Сохраняет чанки заметки.

        ``chunks`` — список кортежей:
        (chunk_index, text, embedding_blob, model, dimension, char_start, char_end).
        chunk_id формируется как ``f"{note_id}:{chunk_index}"``.
        Если передан ``conn``, выполняется внутри уже открытой транзакции
        вызвающего кода (избегает «cannot start a transaction within a transaction»).
        """
        rows = [
            (
                f"{note_id}:{idx}",
                note_id,
                idx,
                text,
                char_start,
                char_end,
                embedding_blob,
                model,
                dimension,
            )
            for idx, text, embedding_blob, model, dimension, char_start, char_end in chunks
        ]
        def _exec(c: sqlite3.Connection) -> None:
            c.execute("DELETE FROM note_chunks WHERE note_id = ?", (note_id,))
            c.executemany(
                """
                INSERT INTO note_chunks
                    (chunk_id, note_id, chunk_index, text, char_start, char_end,
                     embedding_blob, model, dimension)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        if conn is not None:
            _exec(conn)
        else:
            with self.db.transaction() as tx_conn:
                _exec(tx_conn)

    # --------------------------------------------------- note_chunks get
    def get_note_chunks(self, note_id: str, limit: int = 100) -> list[dict[str, Any]]:
        conn = self.db.connect()
        rows = conn.execute(
            """
            SELECT chunk_id, note_id, chunk_index, text, char_start, char_end,
                   embedding_blob, model, dimension, created_at
            FROM note_chunks
            WHERE note_id = ?
            ORDER BY chunk_index
            LIMIT ?
            """,
            (note_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def delete_note_chunks(self, note_id: str) -> int:
        conn = self.db.connect()
        cur = conn.execute("DELETE FROM note_chunks WHERE note_id = ?", (note_id,))
        conn.commit()
        return cur.rowcount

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

        Двухфазная выборка: сначала читаем только ``embedding_blob`` (без
        ``n.content``), отбираем top-K ``note_id`` через векторную математику,
        и только затем подгружаем полный текст заметок.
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
            SELECT e.note_id, e.embedding_blob, e.dimension
            FROM note_embeddings e
            JOIN notes n ON n.note_id = e.note_id
            {where_clause}
            """,
            params,
        ).fetchall()
        if not emb_rows or limit <= 0:
            return []

        vectors: list[bytes] = []
        note_ids: list[str] = []
        dims: dict[str, int] = {}
        query_dim = len(query_embedding)
        for row in emb_rows:
            blob = row["embedding_blob"]
            if blob is None:
                # Legacy-запись без BLOB — пропускаем (или можно сделать ленивый fallback на JSON)
                continue
            if len(blob) != query_dim * 4:
                # Блоб несовпадающей размерности (смена модели) — пропускаем с предупреждением.
                logger.warning(
                    "Пропущен эмбеддинг %s с размерностью %s, ожидается %s",
                    row["note_id"],
                    len(blob) // 4,
                    query_dim,
                )
                continue
            vectors.append(bytes(blob))
            note_ids.append(str(row["note_id"]))
            dims[str(row["note_id"])] = int(row["dimension"] or query_dim)

        if not vectors:
            return []

        # Все векторы должны иметь одинаковую размерность для numpy-матрицы.
        # Берём размерность запроса (все отфильтрованные блобы уже совпадают).
        dim = query_dim
        scores = cosine_scores_matrix(vectors, query_embedding, dim)

        scored: list[tuple[float, str]] = []
        for note_id, sim in zip(note_ids, scores):
            if sim >= min_similarity:
                scored.append((sim, note_id))

        if not scored:
            return []

        scored.sort(key=lambda item: item[0], reverse=True)
        top_scored = scored[:limit]
        top_ids = [note_id for _, note_id in top_scored]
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
        for sim, note_id in top_scored:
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
                    "model": "",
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
