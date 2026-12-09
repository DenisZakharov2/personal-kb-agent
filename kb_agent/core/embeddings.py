"""Семантический поиск по эмбеддингам (P2-C).

Использует sentence-transformers с моделью intfloat/multilingual-e5-small
(рекомендована для русского языка). Эмбеддинги хранятся в таблице
note_embeddings и индексируются через косинусное сходство.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.embeddings")

# Рекомендуемая модель для семантического поиска с поддержкой русского языка.
DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-small"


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
    """Двигатель эмбеддингов: инкодирует текст и ищет по сходству.

    Использует sentence-transformers. Если библиотека не установлена или
    модель недоступна, все методы возвращают понятную ошибку вместо падения.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        device: str | None = None,
    ) -> None:
        self.model_name = model_name
        self.device = device
        self._model: Any = None
        self._available = self._check_available()

    def _check_available(self) -> bool:
        """Проверяет, можно ли использовать sentence-transformers."""
        try:
            self._model_class = __import__("sentence_transformers").SentenceTransformer
            return True
        except ImportError:
            logger.warning(
                "sentence-transformers не установлен — семантический поиск недоступен. "
                "Установите: pip install sentence-transformers"
            )
            self._model_class = None
            return False

    def _load(self) -> bool:
        """Ленивая загрузка модели. Возвращает True при успехе."""
        if not self._available:
            return False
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

    def embed(self, text: str) -> EmbeddingResult | None:
        """Возвращает эмбеддинг текста или None при ошибке."""
        if not self._load():
            return None
        try:
            # e5 модели требуют префикс "query: " для поисковых запросов
            # и "passage: " для документов. Здесь используется общий префикс.
            text_to_embed = text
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

    def embed_notes(self, state: StateManager) -> dict[str, int]:
        """Переиндексирует все заметки: считает эмбеддинги и сохраняет в БД.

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
            if existing is not None:
                stats["skipped"] += 1
                continue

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
        result = self.embed(query)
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
    ) -> list[dict]:
        """Гибридный поиск: FTS5 + семантический, объединённые по note_id.

        Сначала ищет через FTS5 (ключевые слова), затем через семантический
        поиск. Результаты объединяются, семантические добавляются к FTS5
        если их ещё нет в выборке.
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

        # Объединяем: FTS5 результаты первыми, затем семантические новые.
        combined: list[dict] = []
        seen: set[str] = set()

        for r in fts_rows:
            nid = r["note_id"]
            combined.append(
                {
                    "note_id": nid,
                    "title": r.get("title", ""),
                    "tags": r.get("tags", ""),
                    "topic": r.get("topic", ""),
                    "content": r.get("content", ""),
                    "similarity": None,
                    "source_id": r.get("source_id"),
                    "canonical_url": r.get("canonical_url"),
                    "file_path": r.get("file_path"),
                    "model": None,
                    "search_type": "fts",
                    "entities": r.get("entities") or [],
                    "key_claims": r.get("key_claims"),
                    "confidence": r.get("confidence"),
                }
            )
            seen.add(nid)

        for r in semantic_rows:
            nid = r["note_id"]
            if nid in seen:
                continue
            combined.append(
                {
                    "note_id": nid,
                    "title": r.get("title", ""),
                    "tags": r.get("tags", ""),
                    "topic": r.get("topic", ""),
                    "content": r.get("content", ""),
                    "similarity": r.get("similarity"),
                    "source_id": r.get("source_id"),
                    "canonical_url": r.get("canonical_url"),
                    "file_path": r.get("file_path"),
                    "model": r.get("model"),
                    "search_type": "semantic",
                    "entities": r.get("entities") or [],
                    "key_claims": r.get("key_claims"),
                    "confidence": r.get("confidence"),
                }
            )
            seen.add(nid)

        return combined[:limit]

    def is_available(self) -> bool:
        """Возвращает True, если движок эмбеддингов доступен."""
        return self._available and self._load()
