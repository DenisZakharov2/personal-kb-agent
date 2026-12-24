"""Базовые атрибуты и вспомогательные методы конвейера (v0.8.0)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from kb_agent.config import AppConfig
from kb_agent.core.relevance import RelevanceGate
from kb_agent.core.runtime_services import runtime_services
from kb_agent.storage.catalog import CatalogGenerator
from kb_agent.storage.state import StateManager
from kb_agent.storage.vault import VaultManager
from kb_agent.utils.logger import setup_logger

if TYPE_CHECKING:
    from kb_agent.core.embeddings import EmbeddingEngine

logger = setup_logger("kb_agent.processing.pipeline")

# Число подряд идущих ошибок обработки, после которого конвейер останавливается
# («предохранитель»): при недоступном LLM очередь не должна «сгорать» целиком,
# остальные элементы остаются в состоянии 'new' и будут обработаны позже.
# Дополнительно учитывается circuit breaker самого LLMClient: при его срабатывании
# текущий элемент возвращается в 'new' без увеличения backoff.
FAILURE_THRESHOLD = 3


def tg_stats_empty() -> dict[str, int]:
    """Пустая статистика сбора Telegram."""
    return {"new": 0, "spam": 0, "existing": 0}


def yt_stats_empty() -> dict[str, int]:
    """Пустая статистика сбора YouTube."""
    return {"new": 0, "skipped": 0, "with_subtitles": 0}


class PipelineBase:
    """Общее состояние конвейера и вспомогательные методы."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.state = StateManager(config.db_file)
        self.llm = runtime_services.get_llm_client(config)
        self.vault = VaultManager(config)
        self.catalog = CatalogGenerator(self.vault)
        self.relevance: RelevanceGate | None = None
        self._embedding_engine: EmbeddingEngine | None = None  # лениво, при первом embed

    def _embed_note(self, note_id: str, content: str) -> None:
        """Синхронно обновляет embedding заметки (P4); ошибки не роняют конвейер."""
        try:
            if self._embedding_engine is None:
                self._embedding_engine = runtime_services.get_embedding_engine(self.config)
            engine = self._embedding_engine
            if not engine.is_available():
                return
            result = engine.embed(content)
            if result is not None:
                self.state.save_embedding(note_id, result.embedding, result.model, result.dimension)
                # Чанки для точного RAG (P4 B3).
                try:
                    engine.chunk_and_embed_note(self.state, note_id, content)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Чанки не созданы для заметки %s: %s", note_id, exc)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Авто-эмбеддинг заметки %s не выполнен: %s", note_id, exc)

    def _load_profile(self) -> dict:
        """Загружает user_profile.yaml или возвращает пустой профиль."""
        profile_path = Path(self.config.profile_file)
        if not profile_path.exists():
            return {}
        try:
            data = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
            return data.get("user", {}) if isinstance(data, dict) else {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось загрузить профиль: %s", exc)
            return {}

    @staticmethod
    def _make_note_id(received_at: str) -> str:
        """note_id без пробелов: 2026-11-04T10_ab12cd34."""
        stamp = (received_at or "").strip()
        try:
            stamp = datetime.fromisoformat(stamp).strftime("%Y-%m-%dT%H")
        except ValueError:
            if stamp:
                stamp = stamp[:13].replace(" ", "T").replace(":", "")
            else:
                stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
        return f"{stamp}_{uuid.uuid4().hex[:8]}"

    def close(self) -> None:
        self.state.close()

    # Заглушки, переопределяемые mixin'ами/классом Pipeline (для типизации).
    def run(self) -> dict:
        raise NotImplementedError

    def _process_queue(self) -> dict:
        raise NotImplementedError

    def _write_vault_digest(
        self,
        processing: dict,
        tg_stats: dict,
        yt_stats: dict,
    ) -> Path:
        raise NotImplementedError

    def _maybe_build_scheduled_digest(self) -> str | None:
        raise NotImplementedError
