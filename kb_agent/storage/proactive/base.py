"""Базовый класс mixin'ов репозитория проактивных инсайтов (v0.8.0)."""

from __future__ import annotations

import sqlite3
from typing import Any

from kb_agent.storage.db import Database


class ProactiveRepoBase:
    """Общее состояние и заглушки межсекционных методов для mixin'ов."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def _conn(self) -> sqlite3.Connection:
        return self._db.connect()

    # Переопределяется в ProactiveSettingsMixin; объявлен для типизации
    # вызовов из других mixin'ов.
    def get_settings(self) -> dict[str, Any]:
        raise NotImplementedError
