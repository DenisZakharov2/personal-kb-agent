"""Конвейер обработки базы знаний (Этап 2/5, декомпозиция v0.8.0).

Сбор из источников → запись в raw_queue → Relevance Gate → суммаризация через LLM
→ запись в vault (тематические папки) → обновление FTS5-индекса → Каталог.md → Дайджест.md.
Один поток, без дублей конвейеров.

Пакет состоит из:
- ``base.py`` — общее состояние ``PipelineBase`` и статистика;
- ``queue.py`` — обработка очереди, авто-подсказки слияний, связи по тегам;
- ``digest.py`` — дайджест запуска и scheduled-дайджест;
- ``runner.py`` — оркестрация запуска и health summary;
- ``client.py`` — фасадный класс ``Pipeline``.

Импорты ``from kb_agent.processing.pipeline import Pipeline, run_digest``
сохранены; ``run_collection``/``ensure_prompt_seeded`` реэкспортируются для
patch-совместимости тестов.
"""

from __future__ import annotations

from kb_agent.config import AppConfig
from kb_agent.core.prompts import ensure_prompt_seeded
from kb_agent.core.relevance import RelevanceGate
from kb_agent.processing.pipeline.base import (
    FAILURE_THRESHOLD,
    PipelineBase,
    tg_stats_empty,
    yt_stats_empty,
)
from kb_agent.processing.pipeline.client import Pipeline
from kb_agent.processing.pipeline.runner import format_run_digest, run_pipeline
from kb_agent.sources.manager import run_collection
from kb_agent.sources.registry import SourceRegistry, ensure_sources_file


def run_digest(config: AppConfig) -> str:
    """Формирует текстовый дайджест запуска для пользователя."""
    from kb_agent.processing.pipeline.runner import run_digest_impl

    return run_digest_impl(config, Pipeline)


__all__ = [
    "FAILURE_THRESHOLD",
    "Pipeline",
    "PipelineBase",
    "RelevanceGate",
    "SourceRegistry",
    "ensure_prompt_seeded",
    "ensure_sources_file",
    "format_run_digest",
    "run_collection",
    "run_digest",
    "run_pipeline",
    "tg_stats_empty",
    "yt_stats_empty",
]
