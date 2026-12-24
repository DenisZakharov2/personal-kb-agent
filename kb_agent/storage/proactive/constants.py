"""Константы и чистые помощники репозитория проактивных инсайтов.

Выделено из ``storage/proactive.py`` при декомпозиции v0.8.0.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

VALID_PRESETS: tuple[str, ...] = ("off", "quiet", "balanced", "research", "custom")
VALID_CHANNELS: tuple[str, ...] = ("mcp_session_start", "digest", "webui", "manual_only")
VALID_TRIGGERS: tuple[str, ...] = (
    "cluster_convergence",
    "decision_contradiction",
    "blind_spot_risk",
    "cross_domain_bridge",
    "gap_closure",
)
VALID_INSIGHT_STATUSES: tuple[str, ...] = (
    "unread",
    "shown",
    "useful",
    "already_known",
    "irrelevant",
    "snoozed",
)
VALID_ACK_STATUSES: tuple[str, ...] = ("useful", "already_known", "irrelevant", "snoozed")
VALID_PROJECT_STATUSES: tuple[str, ...] = ("active", "paused", "archived")

DEFAULT_CHANNELS: list[str] = ["mcp_session_start", "digest", "webui"]

PRESET_CONFIGS: dict[str, dict[str, Any]] = {
    "off": {
        "enabled": 0,
        "default_threshold": 0.68,
        "max_per_project_week": 0,
        "max_per_day": 0,
        "cooldown_days": 5,
        "enabled_triggers": [],
    },
    "quiet": {
        "enabled": 1,
        "default_threshold": 0.82,
        "max_per_project_week": 1,
        "max_per_day": 1,
        "cooldown_days": 10,
        "enabled_triggers": [
            "decision_contradiction",
            "blind_spot_risk",
            "cluster_convergence",
        ],
    },
    "balanced": {
        "enabled": 1,
        "default_threshold": 0.68,
        "max_per_project_week": 2,
        "max_per_day": 3,
        "cooldown_days": 5,
        "enabled_triggers": list(VALID_TRIGGERS),
    },
    "research": {
        "enabled": 1,
        "default_threshold": 0.58,
        "max_per_project_week": 4,
        "max_per_day": 5,
        "cooldown_days": 2,
        "enabled_triggers": list(VALID_TRIGGERS),
    },
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except (ValueError, TypeError):
        pass
    return []


def _clean_str_list(items: list[str] | None) -> list[str]:
    if not items:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        cleaned = str(item).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def build_project_embedding_text(project: dict[str, Any]) -> str:
    """Формирует канонический текст проекта для векторизации."""
    parts = [
        f"{project.get('title') or ''}.",
        f"Цель: {project.get('goal') or ''}.",
    ]
    approach = _parse_json_list(
        project.get("chosen_approach") or project.get("chosen_approach_json")
    )
    risks = _parse_json_list(project.get("known_risks") or project.get("known_risks_json"))
    questions = _parse_json_list(
        project.get("open_questions") or project.get("open_questions_json")
    )
    constraints = _parse_json_list(project.get("constraints") or project.get("constraints_json"))
    entities = _parse_json_list(project.get("key_entities") or project.get("key_entities_json"))
    if approach:
        parts.append(f"Выбранный путь: {'; '.join(approach)}.")
    if risks:
        parts.append(f"Известные риски и проблемы: {'; '.join(risks)}.")
    if questions:
        parts.append(f"Вопросы: {'; '.join(questions)}.")
    if constraints:
        parts.append(f"Ограничения: {'; '.join(constraints)}.")
    if entities:
        parts.append(f"Сущности: {', '.join(entities)}.")
    return " ".join(p for p in parts if p.strip())


def effective_cooldown_days(
    project: dict[str, Any],
    settings: dict[str, Any],
    trigger_state: dict[str, Any],
) -> int:
    """Вычисляет эффективный cooldown (удваивается при >= 3 отказах подряд)."""
    proj_cd = project.get("cooldown_days")
    base_cd = int(proj_cd if proj_cd is not None else settings.get("cooldown_days", 5))
    dismissals = int(trigger_state.get("consecutive_dismissals") or 0)
    return base_cd * 2 if dismissals >= 3 else base_cd
