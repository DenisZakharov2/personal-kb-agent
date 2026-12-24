"""Класс Pipeline: композиция mixin'ов обработки очереди и дайджестов (v0.8.0)."""

from __future__ import annotations

from kb_agent.processing.pipeline.digest import PipelineDigestMixin
from kb_agent.processing.pipeline.queue import PipelineQueueMixin
from kb_agent.processing.pipeline.runner import run_pipeline


class Pipeline(PipelineQueueMixin, PipelineDigestMixin):
    """Один конвейер наполнения базы знаний."""

    def run(self) -> dict:
        """Запускает полный конвейер: сбор + обработка."""
        return run_pipeline(self)
