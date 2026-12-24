"""Фасад репозитория проактивных инсайтов (v0.8.0).

Собирает секции ``settings``, ``projects`` и ``insights`` в единый
``ProactiveRepository`` с прежним публичным API.
"""

from __future__ import annotations

from kb_agent.storage.proactive.insights import ProactiveInsightsMixin
from kb_agent.storage.proactive.projects import ProactiveProjectsMixin
from kb_agent.storage.proactive.settings import ProactiveSettingsMixin


class ProactiveRepository(
    ProactiveSettingsMixin,
    ProactiveProjectsMixin,
    ProactiveInsightsMixin,
):
    """Доменный репозиторий для проактивных инсайтов и контекстов проектов."""
