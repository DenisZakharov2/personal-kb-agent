"""Семантический поиск по эмбеддингам (P2-C, провайдеры — P4).

Провайдеры: локальный sentence-transformers (модель
intfloat/multilingual-e5-small, рекомендована для русского языка) и
OpenAI-совместимые endpoint /embeddings (ollama/openai/custom).
Эмбеддинги хранятся в таблице note_embeddings.
"""

from __future__ import annotations

import importlib
import math
import re
from dataclasses import dataclass
from typing import Any

import httpx

from kb_agent.config import AppConfig
from kb_agent.processing.privacy import is_local_provider
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.embeddings")

# Рекомендуемая модель для семантического поиска с поддержкой русского языка.
DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-small"

_REMOTE_PROVIDERS = ("ollama", "openai", "custom")
_REMOTE_DEFAULT_MODELS = {
    "ollama": "nomic-embed-text",
    "openai": "text-embedding-3-small",
    "custom": "text-embedding-3-small",
}
_REMOTE_DEFAULT_BASE_URLS = {
    "ollama": "http://localhost:11434/v1",
    "openai": "https://api.openai.com/v1",
    "custom": "https://api.openai.com/v1",
}


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Косинусное сходство между двумя векторами."""
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


@dataclass
class EmbeddingResult:
    """Результат эмбеддинга одного текста."""

    text: str
    embedding: list[float]
    model: str
    dimension: int


class EmbeddingEngine:
    """Двигатель эмбеддингов: кодирует текст и ищет по сходству.

    Использует sentence-transformers. Если библиотека не установлена или
    модель недоступна, все методы возвращают понятную ошибку вместо падения.
    """

    def __init__(
        self,
        model_name: str | None = None,
        device: str | None = None,
        *,
        config: AppConfig | None = None,
        provider: str | None = None,
    ) -> None:
        self.config = config
        raw_provider = (
            provider
            or (config.embedding_provider if config is not None else "")
            or "sentence-transformers"
        )
        normalized = raw_provider.strip().lower()
        if normalized in ("local", "st", "sentence_transformers"):
            normalized = "sentence-transformers"
        if normalized not in ("sentence-transformers", *_REMOTE_PROVIDERS):
            raise ValueError(
                f"Неизвестный провайдер embeddings: {raw_provider!r} "
                "(доступны: sentence-transformers, ollama, openai, custom)"
            )
        self.provider = normalized
        self.is_remote = self.provider in _REMOTE_PROVIDERS
        configured_model = (config.embedding_model if config is not None else "") or ""
        if model_name:
            self.model_name = model_name
        elif self.is_remote and configured_model != DEFAULT_EMBEDDING_MODEL:
            self.model_name = configured_model
        elif self.is_remote:
            self.model_name = _REMOTE_DEFAULT_MODELS[self.provider]
        else:
            self.model_name = configured_model or DEFAULT_EMBEDDING_MODEL
        self.device = device
        self._model: Any = None
        self._http_client: httpx.Client | None = None
        self._available = self._check_available()

    def _base_url(self) -> str:
        if self.config is not None:
            url = (self.config.embedding_base_url or "").strip()
            if url:
                return url.rstrip("/")
            return self.config.openai_base_url.rstrip("/")
        return _REMOTE_DEFAULT_BASE_URLS.get(self.provider, "")

    def _api_key(self) -> str | None:
        if self.config is not None:
            key = (self.config.embedding_api_key or "").strip()
            if key:
                return key
            return self.config.openai_api_key
        return None

    def _check_available(self) -> bool:
        """Проверяет доступность провайдера (импорт локальной либы / privacy)."""
        if self.is_remote:
            if (
                self.config is not None
                and self.config.local_processing_mode
                and not is_local_provider(self.provider, self._base_url())
            ):
                logger.error(
                    "Режим локальной обработки запрещает внешнего провайдера embeddings %s (%s)",
                    self.provider,
                    self._base_url(),
                )
                return False
            return True
        try:
            self._model_class = importlib.import_module("sentence_transformers").SentenceTransformer
            return True
        except ImportError:
            logger.warning(
                "sentence-transformers не установлен — семантический поиск недоступен. "
                "Установите: pip install sentence-transformers"
            )
            self._model_class = None
            return False

    def _load(self) -> bool:
        """Ленивая загрузка локальной модели (для remote — просто проверка)."""
        if not self._available:
            return False
        if self.is_remote:
            return True
        if self._model is not None:
            return True
        try:
            kwargs: dict[str, Any] = {}
            if self.device:
                kwargs["device"] = self.device
            self._model = self._model_class(self.model_name, **kwargs)
            logger.info("Модель эмбеддингов загружена: %s", self.model_name)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("Не удалось загрузить модель эмбеддингов %s: %s", self.model_name, exc)
            self._available = False
            return False

    def _get_http_client(self) -> httpx.Client:
        if self._http_client is None:
            self._http_client = httpx.Client(timeout=60.0, trust_env=False)
        return self._http_client

    def close(self) -> None:
        """Закрывает постоянный HTTP-клиент (keep-alive пул)."""
        client = self._http_client
        if client is not None:
            self._http_client = None
            client.close()

    def _embed_remote(self, text: str) -> EmbeddingResult | None:
        url = f"{self._base_url()}/embeddings"
        headers = {"Content-Type": "application/json"}
        api_key = self._api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            client = self._get_http_client()
            response = client.post(
                url, json={"input": [text], "model": self.model_name}, headers=headers
            )
            response.raise_for_status()
            data = response.json()
            vector = [float(v) for v in data["data"][0]["embedding"]]
        except Exception as exc:  # noqa: BLE001
            logger.error("Ошибка embeddings endpoint %s: %s", url, exc)
            return None
        return EmbeddingResult(
            text=text, embedding=vector, model=self.model_name, dimension=len(vector)
        )

    def embed(self, text: str, *, is_query: bool = False) -> EmbeddingResult | None:
        """Возвращает эмбеддинг текста или None при ошибке."""
        if not self._load():
            return None
        text_to_embed = text
        if "e5" in self.model_name.lower():
            prefix = "query: " if is_query else "passage: "
            if not text.startswith(("query: ", "passage: ")):
                text_to_embed = f"{prefix}{text}"
        if self.is_remote:
            return self._embed_remote(text_to_embed)
        try:
            embedding = self._model.encode([text_to_embed], normalize_embeddings=True)
            vec = embedding[0].tolist()
            return EmbeddingResult(
                text=text,
                embedding=vec,
                model=self.model_name,
                dimension=len(vec),
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Ошибка кодирования текста: %s", exc)
            return None

    def embed_notes(self, state: StateManager, force: bool = False) -> dict[str, int]:
        """Переиндексирует все заметки: считает эмбеддинги и сохраняет в БД.

        При ``force=True`` пересчитывает эмбеддинги и чанки даже для уже
        проиндексированных заметок (если сменилась модель или отсутствуют чанки).

        Возвращает статистику: {"indexed": N, "skipped": N, "errors": N}.
        """
        stats = {"indexed": 0, "skipped": 0, "errors": 0}
        if not self._load():
            stats["errors"] = -1
            return stats

        notes = state.list_notes_by_period(
            include_archived=False,
            include_private=True,
            limit=5000,
        )
        for note in notes:
            note_id = note["note_id"]
            existing = state.get_embedding(note_id)
            if existing is not None and not force:
                stats["skipped"] += 1
                continue
            # force=True — всегда пересчитываем эмбеддинг и чанки (DoD P0-06).

            content = note.get("content") or ""
            if not content.strip():
                stats["skipped"] += 1
                continue

            result = self.embed(content)
            if result is None:
                stats["errors"] += 1
                continue

            try:
                state.save_embedding(
                    note_id=note_id,
                    embedding=result.embedding,
                    model=result.model,
                    dimension=result.dimension,
                )
                stats["indexed"] += 1
                # Чанки для точного RAG по длинным документам (P4 B3).
                try:
                    self.chunk_and_embed_note(state, note_id, content)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Чанки не созданы для %s: %s", note_id, exc)
            except Exception as exc:  # noqa: BLE001
                logger.error("Не удалось сохранить эмбеддинг для %s: %s", note_id, exc)
                stats["errors"] += 1

        logger.info(
            "Эмбеддинги: индексировано=%s, пропущено=%s, ошибок=%s",
            stats["indexed"],
            stats["skipped"],
            stats["errors"],
        )
        return stats

    def semantic_search(
        self,
        state: StateManager,
        query: str,
        limit: int = 10,
        min_similarity: float = 0.3,
        include_private: bool = True,
    ) -> list[dict]:
        """Семантический поиск заметок по запросу.

        Возвращает список заметок с полями: note_id, title, tags, topic,
        content, similarity, source_id, canonical_url, file_path, model.

        ``include_private=False`` исключает приватные заметки (нужно для
        внешнего MCP-агента, см. 6.2).
        """
        result = self.embed(query, is_query=True)
        if result is None:
            return []

        return state.semantic_search(
            query_embedding=result.embedding,
            limit=limit,
            min_similarity=min_similarity,
            include_private=include_private,
        )

    def hybrid_search(
        self,
        state: StateManager,
        query: str,
        limit: int = 10,
        min_similarity: float = 0.3,
        fts_limit: int = 20,
        include_private: bool = True,
        alpha: float = 0.6,
    ) -> list[dict]:
        """Гибридный поиск: score = alpha·fts_score + (1−alpha)·cosine (P4).

        fts_score — нормализованный bm25 rank из FTS5 в [0,1], cosine —
        семантическое сходство в [0,1]. Заметка только из одного поиска
        получает 0 от другого. Сортировка по убыванию комбинированного score.
        search_type: fts / semantic / hybrid (найдена обоими).
        """
        # FTS5 часть
        fts_rows = state.search(
            query,
            limit=fts_limit,
            include_archived=False,
            include_private=include_private,
        )

        # Семантическая часть
        semantic_rows = self.semantic_search(
            state,
            query,
            limit=limit,
            min_similarity=min_similarity,
            include_private=include_private,
        )

        weight = max(0.0, min(1.0, float(alpha)))

        def _fts_score(row: dict) -> float:
            rank = row.get("rank")
            if isinstance(rank, (int, float)):
                magnitude = abs(float(rank))
                return magnitude / (1.0 + magnitude) if magnitude > 0 else 0.0
            return 0.0

        merged: dict[str, dict] = {}
        for row in fts_rows:
            nid = str(row["note_id"])
            merged[nid] = {
                "note_id": nid,
                "title": row.get("title", ""),
                "tags": row.get("tags", ""),
                "topic": row.get("topic", ""),
                "content": row.get("content", ""),
                "similarity": None,
                "source_id": row.get("source_id"),
                "canonical_url": row.get("canonical_url"),
                "file_path": row.get("file_path"),
                "model": None,
                "search_type": "fts",
                "entities": row.get("entities") or [],
                "key_claims": row.get("key_claims"),
                "confidence": row.get("confidence"),
                "fts_score": _fts_score(row),
                "semantic_score": 0.0,
            }
        for row in semantic_rows:
            nid = str(row["note_id"])
            semantic_score = max(0.0, min(1.0, float(row.get("similarity") or 0.0)))
            existing = merged.get(nid)
            if existing is None:
                merged[nid] = {
                    "note_id": nid,
                    "title": row.get("title", ""),
                    "tags": row.get("tags", ""),
                    "topic": row.get("topic", ""),
                    "content": row.get("content", ""),
                    "similarity": row.get("similarity"),
                    "source_id": row.get("source_id"),
                    "canonical_url": row.get("canonical_url"),
                    "file_path": row.get("file_path"),
                    "model": row.get("model"),
                    "search_type": "semantic",
                    "entities": row.get("entities") or [],
                    "key_claims": row.get("key_claims"),
                    "confidence": row.get("confidence"),
                    "fts_score": 0.0,
                    "semantic_score": semantic_score,
                }
            else:
                existing["similarity"] = row.get("similarity")
                if row.get("entities"):
                    existing["entities"] = row.get("entities") or []
                existing["model"] = row.get("model")
                existing["search_type"] = "hybrid"
                existing["semantic_score"] = semantic_score
        combined = list(merged.values())
        for item in combined:
            item["score"] = round(
                weight * float(item["fts_score"]) + (1.0 - weight) * float(item["semantic_score"]),
                6,
            )
        combined.sort(key=lambda item: (-float(item["score"]), str(item["note_id"])))
        return combined[:limit]

    # ------------------------------------------------------------------ chunking
    def chunk_text(
        self,
        text: str,
        *,
        min_chunk_chars: int = 1600,
        max_chunk_chars: int = 2200,
        overlap_chars: int = 300,
    ) -> list[tuple[int, str, int, int]]:
        """Разбивает текст на чанки для точного RAG по длинным документам.

        Возвращает список ``(chunk_index, chunk_text, char_start, char_end)``.

        Правила:
        - Если текст короче ``min_chunk_chars`` — один чанк (весь текст).
        - Иначе разбиваем по абзацам/предложениям на чанки
          ``min_chunk_chars``–``max_chunk_chars`` символов с перекрытием
          ``overlap_chars``.
        """
        if not text.strip():
            return []
        text = text.strip()
        if len(text) <= min_chunk_chars:
            return [(0, text, 0, len(text))]

        # Разбиваем на абзацы (пустая строка между ними)
        paragraphs = re.split(r"\n\s*\n", text)
        chunks: list[tuple[int, str, int, int]] = []
        idx = 0
        current = ""
        current_start = 0
        pos = 0  # абсолютная позиция в исходном тексте

        for para in paragraphs:
            para = para.strip()
            if not para:
                continue
            para_len = len(para)
            # Если текущий чанк + абзац превышает max — сохраняем текущий и начинаем новый
            if current and len(current) + 1 + para_len > max_chunk_chars:
                chunks.append((idx, current, current_start, pos))
                idx += 1
                # Перекрытие: берём конец предыдущего чанка как начало нового
                overlap = current[-overlap_chars:] if overlap_chars > 0 else ""
                current = overlap + " " + para if overlap else para
                current_start = pos - len(overlap) if overlap else pos
                pos += len(para) + 1
                continue
            if not current:
                current = para
                current_start = pos
            else:
                current = current + "\n\n" + para
            pos += len(para) + 2  # +2 за \n\n

        if current:
            chunks.append((idx, current, current_start, pos))

        return chunks

    def chunk_and_embed_note(
        self,
        state: StateManager,
        note_id: str,
        content: str | None = None,
    ) -> int:
        """Разбивает заметку на чанки, считает эмбеддинги и сохраняет в ``note_chunks``.

        Возвращает количество созданных чанков.
        """
        if content is None:
            note = state.get_note(note_id)
            if note is None:
                return 0
            content = note.get("content") or ""

        chunks = self.chunk_text(content)
        if not chunks:
            return 0

        chunk_rows: list[tuple[int, str, bytes, str, int, int, int]] = []
        for chunk_index, chunk_text_val, char_start, char_end in chunks:
            result = self.embed(chunk_text_val)
            if result is None:
                continue
            from kb_agent.utils.vector_math import pack_vector

            embedding_blob = pack_vector(result.embedding)
            chunk_rows.append(
                (
                    chunk_index,
                    chunk_text_val,
                    embedding_blob,
                    result.model,
                    result.dimension,
                    char_start,
                    char_end,
                )
            )

        if not chunk_rows:
            return 0

        state.embeddings.save_note_chunks(note_id, chunk_rows)
        return len(chunk_rows)

    def semantic_search_chunks(
        self,
        state: StateManager,
        query: str,
        limit: int = 10,
        min_similarity: float = 0.3,
        include_private: bool = True,
    ) -> list[dict]:
        """Семантический поиск по чанкам ``note_chunks`` с агрегацией по заметке.

        Алгоритм (согласно ТЗ B3):
        1. Находим top-limit*4 чанков по косинусному сходству.
        2. Группируем по note_id: скор заметки = 0.8·max_chunk + 0.2·second_chunk
           (или max, если чанк один).
        3. Возвращаем top-limit заметок с ``best_chunk_text``.
        """
        result = self.embed(query, is_query=True)
        if result is None:
            return []

        conn = state.db.connect()
        conditions: list[str] = []
        params: list[object] = []
        if not include_private:
            conditions.append("(COALESCE(n.is_private, 0) = 0)")
        conditions.append("(COALESCE(n.is_archived, 0) = 0)")
        where_clause = "WHERE " + " AND ".join(conditions)

        # Читаем все чанки с эмбеддингами (фильтр по приватности/архиву через notes)
        chunk_rows = conn.execute(
            f"""
            SELECT c.chunk_id, c.note_id, c.chunk_index, c.text, c.char_start, c.char_end,
                   c.embedding_blob, c.model, c.dimension
            FROM note_chunks c
            JOIN notes n ON n.note_id = c.note_id
            {where_clause}
            """,
            params,
        ).fetchall()

        if not chunk_rows:
            return []

        from kb_agent.utils.vector_math import cosine_scores_matrix

        vectors: list[bytes] = []
        chunk_infos: list[dict] = []
        for row in chunk_rows:
            blob = row["embedding_blob"]
            if blob is None:
                continue
            vectors.append(bytes(blob))
            chunk_infos.append(
                {
                    "chunk_id": row["chunk_id"],
                    "note_id": row["note_id"],
                    "chunk_index": row["chunk_index"],
                    "text": row["text"],
                    "char_start": row["char_start"],
                    "char_end": row["char_end"],
                    "model": row["model"],
                }
            )

        if not vectors:
            return []

        # Размерность берём из эмбеддинга запроса (не max по хранимым блобам),
        # чтобы не падать на смешанных размерностях (384 vs 768).
        dim = len(result.embedding)
        # Фильтруем блобы чанков с несовпадающей размерностью.
        valid_vectors: list[bytes] = []
        valid_infos: list[dict] = []
        skipped_chunks = 0
        for info, blob in zip(chunk_infos, vectors):
            if len(blob) != dim * 4:
                skipped_chunks += 1
                logger.warning(
                    "Пропущен чанк %s с размерностью %s, ожидается %s",
                    info["chunk_id"],
                    len(blob) // 4,
                    dim,
                )
                continue
            valid_vectors.append(blob)
            valid_infos.append(info)

        if not valid_vectors:
            if skipped_chunks:
                logger.warning(
                    "Все %d чанков пропущены из-за несовпадения размерности", skipped_chunks
                )
            return []

        scores = cosine_scores_matrix(valid_vectors, result.embedding, dim)

        # Собираем scored чанки
        scored_chunks: list[tuple[float, dict]] = []
        for info, sim in zip(valid_infos, scores):
            if sim >= min_similarity:
                scored_chunks.append((sim, info))

        if not scored_chunks:
            return []

        scored_chunks.sort(key=lambda x: x[0], reverse=True)
        top_chunks = scored_chunks[: limit * 4]

        # Агрегация по note_id
        note_best: dict[str, list[tuple[float, dict]]] = {}
        for sim, info in top_chunks:
            nid = info["note_id"]
            note_best.setdefault(nid, []).append((sim, info))

        note_scores: list[tuple[float, str, dict]] = []
        for nid, chunks in note_best.items():
            chunks.sort(key=lambda x: x[0], reverse=True)
            max_sim = chunks[0][0]
            if len(chunks) == 1:
                combined = max_sim
            else:
                second_sim = chunks[1][0]
                combined = 0.8 * max_sim + 0.2 * second_sim
            best_chunk = chunks[0][1]
            note_scores.append((combined, nid, best_chunk))

        note_scores.sort(key=lambda x: x[0], reverse=True)
        top_notes = note_scores[:limit]

        note_ids = [nid for _sim, nid, _chunk in top_notes]
        notes_by_id: dict[str, Any] = {}
        if note_ids:
            placeholders = ",".join("?" for _ in note_ids)
            note_rows = conn.execute(
                f"""
                SELECT note_id, title, tags, topic, source_id,
                       canonical_url, file_path, content, key_claims, confidence
                FROM notes WHERE note_id IN ({placeholders})
                """,
                tuple(note_ids),
            ).fetchall()
            notes_by_id = {row["note_id"]: row for row in note_rows}

        top: list[dict] = []
        for sim, nid, best_chunk in top_notes:
            note_row = notes_by_id.get(nid)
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
                    "model": best_chunk.get("model", ""),
                    "key_claims": note_row["key_claims"],
                    "confidence": note_row["confidence"],
                    "best_chunk_text": best_chunk["text"],
                    "best_chunk_index": best_chunk["chunk_index"],
                }
            )
        for item in top:
            item["entities"] = [
                e["name"] for e in state.graph.get_note_facts(str(item["note_id"]))["entities"]
            ]
        return top

    def is_available(self) -> bool:
        """Возвращает True, если движок эмбеддингов доступен."""
        return self._available and self._load()
