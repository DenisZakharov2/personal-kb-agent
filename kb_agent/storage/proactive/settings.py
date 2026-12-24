"""Настройки проактивных инсайтов (``proactive_settings``)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from kb_agent.storage.proactive.base import ProactiveRepoBase
from kb_agent.storage.proactive.constants import (
    PRESET_CONFIGS,
    VALID_CHANNELS,
    VALID_PRESETS,
    VALID_TRIGGERS,
    _clean_str_list,
    _parse_json_list,
    _utc_now_iso,
)


class ProactiveSettingsMixin(ProactiveRepoBase):
    """Чтение и валидируемое обновление singleton-настроек."""

    def _row_to_settings(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "enabled": bool(row["enabled"]),
            "preset": str(row["preset"]),
            "delivery_channels": _parse_json_list(row["delivery_channels_json"]),
            "enabled_triggers": _parse_json_list(row["enabled_triggers_json"]),
            "default_threshold": float(row["default_threshold"]),
            "max_per_day": int(row["max_per_day"]),
            "max_per_project_week": int(row["max_per_project_week"]),
            "cooldown_days": int(row["cooldown_days"]),
            "window_days": int(row["window_days"]),
            "onboarding_completed": bool(row["onboarding_completed"]),
            "updated_at": str(row["updated_at"]),
        }

    def get_settings(self) -> dict[str, Any]:
        """Возвращает текущие настройки из singleton-строки proactive_settings(id=1)."""
        conn = self._conn()
        row = conn.execute("SELECT * FROM proactive_settings WHERE id = 1").fetchone()
        if row is None:
            with self._db.transaction() as tx:
                tx.execute("INSERT OR IGNORE INTO proactive_settings (id) VALUES (1)")
            row = conn.execute("SELECT * FROM proactive_settings WHERE id = 1").fetchone()
        assert row is not None
        return self._row_to_settings(row)

    def configure_settings(
        self,
        *,
        preset: str | None = None,
        delivery_channels: list[str] | None = None,
        enabled_triggers: list[str] | None = None,
        default_threshold: float | None = None,
        max_per_day: int | None = None,
        max_per_project_week: int | None = None,
        cooldown_days: int | None = None,
        window_days: int | None = None,
        onboarding_completed: bool | None = None,
    ) -> dict[str, Any]:
        """Обновляет настройки проактивных инсайтов в транзакции BEGIN IMMEDIATE + SAVEPOINT."""
        current = self.get_settings()

        new_preset = preset if preset is not None else current["preset"]
        if new_preset not in VALID_PRESETS:
            raise ValueError(f"Неизвестный пресет: {new_preset}. Допустимы: {VALID_PRESETS}")

        enabled = 1 if current["enabled"] else 0
        threshold = float(current["default_threshold"])
        per_day = int(current["max_per_day"])
        per_week = int(current["max_per_project_week"])
        cooldown = int(current["cooldown_days"])
        window = int(current["window_days"])
        channels = list(current["delivery_channels"])
        triggers = list(current["enabled_triggers"])

        if preset is not None and preset in PRESET_CONFIGS:
            cfg = PRESET_CONFIGS[preset]
            enabled = int(cfg["enabled"])
            threshold = float(cfg["default_threshold"])
            per_day = int(cfg["max_per_day"])
            per_week = int(cfg["max_per_project_week"])
            cooldown = int(cfg["cooldown_days"])
            triggers = list(cfg["enabled_triggers"])
        elif preset == "custom":
            enabled = 1

        has_manual_override = any(
            v is not None
            for v in (
                enabled_triggers,
                default_threshold,
                max_per_day,
                max_per_project_week,
                cooldown_days,
                window_days,
            )
        )

        if delivery_channels is not None:
            cleaned_channels = _clean_str_list(delivery_channels)
            invalid_ch = [c for c in cleaned_channels if c not in VALID_CHANNELS]
            if invalid_ch:
                raise ValueError(f"Недопустимые каналы доставки: {invalid_ch}")
            channels = cleaned_channels

        if enabled_triggers is not None:
            cleaned_triggers = _clean_str_list(enabled_triggers)
            invalid_tr = [t for t in cleaned_triggers if t not in VALID_TRIGGERS]
            if invalid_tr:
                raise ValueError(f"Недопустимые триггеры: {invalid_tr}")
            triggers = cleaned_triggers

        if default_threshold is not None:
            if not (0.40 <= float(default_threshold) <= 0.95):
                raise ValueError("default_threshold должен быть в диапазоне [0.40, 0.95]")
            threshold = float(default_threshold)

        if max_per_day is not None:
            if not (0 <= int(max_per_day) <= 20):
                raise ValueError("max_per_day должен быть в диапазоне [0, 20]")
            per_day = int(max_per_day)

        if max_per_project_week is not None:
            if not (0 <= int(max_per_project_week) <= 20):
                raise ValueError("max_per_project_week должен быть в диапазоне [0, 20]")
            per_week = int(max_per_project_week)

        if cooldown_days is not None:
            if not (1 <= int(cooldown_days) <= 60):
                raise ValueError("cooldown_days должен быть в диапазоне [1, 60]")
            cooldown = int(cooldown_days)

        if window_days is not None:
            if not (3 <= int(window_days) <= 90):
                raise ValueError("window_days должен быть в диапазоне [3, 90]")
            window = int(window_days)

        if has_manual_override and new_preset != "off":
            new_preset = "custom"
            enabled = 1

        onboarded = (
            int(bool(onboarding_completed))
            if onboarding_completed is not None
            else int(bool(current["onboarding_completed"]))
        )
        now = _utc_now_iso()

        with self._db.transaction() as tx, self._db.savepoint("sp_proactive_settings"):
            tx.execute(
                """
                    UPDATE proactive_settings
                    SET enabled = ?,
                        preset = ?,
                        delivery_channels_json = ?,
                        enabled_triggers_json = ?,
                        default_threshold = ?,
                        max_per_day = ?,
                        max_per_project_week = ?,
                        cooldown_days = ?,
                        window_days = ?,
                        onboarding_completed = ?,
                        updated_at = ?
                    WHERE id = 1
                    """,
                (
                    enabled,
                    new_preset,
                    json.dumps(channels, ensure_ascii=False),
                    json.dumps(triggers, ensure_ascii=False),
                    threshold,
                    per_day,
                    per_week,
                    cooldown,
                    window,
                    onboarded,
                    now,
                ),
            )
        return self.get_settings()
