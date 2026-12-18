"""Семантический поиск по эмбеддингам (P2-C, провайдеры — P4).

Провайдеры: локальный sentence-transformers (модель
intfloat/multilingual-e5-small, рекомендована для русского языка) и
OpenAI-совместимые endpoint /embeddings (ollama/openai/custom).
Эмбеддинги хранятся в таблице note_embeddings.
"""

from __future__ import annotations

import math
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
    """Двигатель эмбеддингов: инкодирует текст и ищет по сходству.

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

    def _embed_remote(self, text: str) -> EmbeddingResult | None:
        url = f"{self._base_url()}/embeddings"
        headers = {"Content-Type": "application/json"}
        api_key = self._api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            with httpx.Client(timeout=60.0) as client:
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

    def is_available(self) -> bool:
        """Возвращает True, если движок эмбеддингов доступен."""
        return self._available and self._load()
