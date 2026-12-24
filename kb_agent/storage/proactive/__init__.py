"""Репозиторий проактивных авто-инсайтов, настроек и контекстов проектов (v0.7.0).

Хранит:
- ``proactive_settings`` (singleton id=1) — пресет, каналы доставки, триггеры, пороги;
- ``project_contexts`` — активные проекты, выбранный путь (``chosen_approach_json``),
  известные риски (``known_risks_json``), открытые вопросы, ограничения и эмбеддинг;
- ``proactive_insights`` — очередь инсайтов с дедупликацией по ``evidence_fingerprint``;
- ``proactive_trigger_state`` — курсоры триггеров, cooldown и адаптивная калибровка.

Многошаговые операции записи выполняются атомарно в ``BEGIN IMMEDIATE`` + ``SAVEPOINT``.
Приватные заметки (``is_private = 1``) исключаются по умолчанию (``include_private=False``).

В v0.8.0 модуль декомпозирован в пакет (``constants``/``settings``/``projects``/
``insights``/``repository``); импорт ``from kb_agent.storage.proactive import
ProactiveRepository`` сохранён.
"""

from __future__ import annotations

from kb_agent.storage.proactive.constants import (
    DEFAULT_CHANNELS,
    PRESET_CONFIGS,
    VALID_ACK_STATUSES,
    VALID_CHANNELS,
    VALID_INSIGHT_STATUSES,
    VALID_PRESETS,
    VALID_PROJECT_STATUSES,
    VALID_TRIGGERS,
    build_project_embedding_text,
    effective_cooldown_days,
)
from kb_agent.storage.proactive.repository import ProactiveRepository

__all__ = [
    "DEFAULT_CHANNELS",
    "PRESET_CONFIGS",
    "VALID_ACK_STATUSES",
    "VALID_CHANNELS",
    "VALID_INSIGHT_STATUSES",
    "VALID_PRESETS",
    "VALID_PROJECT_STATUSES",
    "VALID_TRIGGERS",
    "ProactiveRepository",
    "build_project_embedding_text",
    "effective_cooldown_days",
]
