"""Reranker поверх гибридной выдачи (P4-optional).

Cross-encoder (sentence-transformers) переоценивает пары (запрос, текст)
и сортирует результаты точнее би-энкодера. Без установленного extra
`rerank` rerank — no-op: выдача возвращается как есть.
"""

from __future__ import annotations

import importlib
import threading
from typing import Any

from kb_agent.config import AppConfig
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.reranker")

DEFAULT_RERANKER_MODEL = "BAAI/bge-reranker-v2-m3"
_MODEL_CACHE: dict[str, Any] = {}
_MODEL_CACHE_LOCK = threading.Lock()


class Reranker:
    """Переоценка результатов поиска cross-encoder моделью."""

    def __init__(
        self,
        model_name: str | None = None,
        *,
        config: AppConfig | None = None,
    ) -> None:
        configured = (getattr(config, "reranker_model", "") or "") if config else ""
        self.model_name = model_name or configured or DEFAULT_RERANKER_MODEL
        self._model: Any = None
        self._available = self._check_available()

    def _check_available(self) -> bool:
        try:
            self._model_class = importlib.import_module("sentence_transformers").CrossEncoder
            return True
        except ImportError:
            logger.warning(
                "sentence-transformers не установлен — reranker недоступен. "
                "Установите: pip install '.[rerank]'"
            )
            self._model_class = None
            return False

    def is_available(self) -> bool:
        """Доступна ли cross-encoder модель (с ленивой загрузкой)."""
        if not self._available:
            return False
        if self._model is not None:
            return True
        try:
            with _MODEL_CACHE_LOCK:
                cached = _MODEL_CACHE.get(self.model_name)
                if cached is None:
                    cached = self._model_class(self.model_name)
                    _MODEL_CACHE[self.model_name] = cached
                    logger.info("Reranker модель загружена: %s", self.model_name)
                self._model = cached
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("Не удалось загрузить reranker %s: %s", self.model_name, exc)
            self._available = False
            return False

    def score(self, query: str, texts: list[str]) -> list[float] | None:
        """Оценки релевантности для каждого текста; None при недоступности."""
        if not texts or not self.is_available():
            return None
        try:
            pairs = [[query, text] for text in texts]
            scores = self._model.predict(pairs)
            return [float(s) for s in scores]
        except Exception as exc:  # noqa: BLE001
            logger.error("Ошибка reranker: %s", exc)
            return None


def rerank_hits(query: str, hits: list[dict], reranker: Reranker) -> list[dict]:
    """Пересортировать dict-выдачу по cross-encoder оценкам (добавляет rerank_score)."""
    if not hits:
        return hits
    texts = [f"{hit.get('title') or ''}\n{hit.get('content') or ''}" for hit in hits]
    scores = reranker.score(query, texts)
    if scores is None:
        return hits
    reranked = []
    for hit, score in zip(hits, scores, strict=True):
        reranked.append({**hit, "rerank_score": round(score, 6)})
    reranked.sort(key=lambda h: -float(h["rerank_score"]))
    return reranked
