"""Пре-фильтр Фазы 1: порог, дедупликация, cooldown и бюджет частоты.

Выделено из ``core/proactive_insights.py`` при декомпозиции v0.8.0.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kb_agent.core.proactive_insights.types import (
    ScanReport,
    TriggerCandidate,
    _parse_dt,
)
from kb_agent.storage.proactive import effective_cooldown_days
from kb_agent.storage.state import StateManager


def passes_prefilter(
    state: StateManager,
    cand: TriggerCandidate,
    settings: dict[str, Any],
    now: datetime,
    report: ScanReport,
) -> bool:
    """Проверяет порог, fingerprint-дубли, cooldown и дневной/недельный бюджет."""
    proj = cand.project
    t_state = state.proactive.get_trigger_state(proj["project_id"], cand.trigger_type)

    base_threshold = float(
        proj["sensitivity_threshold"]
        if proj.get("sensitivity_threshold") is not None
        else settings["default_threshold"]
    )
    min_score = max(base_threshold, float(t_state["effective_min_score"]))
    if cand.severity == "urgent" and cand.trigger_type in (
        "decision_contradiction",
        "blind_spot_risk",
    ):
        min_score = max(0.40, min_score - 0.10)

    if cand.trigger_score < min_score:
        report.bump_skip("below_threshold")
        return False

    if state.proactive.has_fingerprint(cand.evidence_fingerprint):
        report.bump_skip("duplicate_fingerprint")
        return False

    if not cand.bypasses_cooldown and t_state.get("last_fired_at"):
        last_dt = _parse_dt(t_state["last_fired_at"])
        cd_days = effective_cooldown_days(proj, settings, t_state)
        if last_dt and (now - last_dt) < timedelta(days=cd_days):
            report.bump_skip("cooldown")
            return False

    # Бюджет частоты (Rate Budget)
    max_day = int(settings["max_per_day"])
    max_week = int(settings["max_per_project_week"])
    today_total = state.proactive.count_insights_today()
    proj_week = state.proactive.count_insights_project_week(proj["project_id"])

    if cand.severity == "urgent":
        urgent_today = state.proactive.count_insights_today(
            project_id=proj["project_id"], urgent_only=True
        )
        if urgent_today >= 1:
            report.bump_skip("urgent_daily_limit")
            return False
    else:
        if max_day <= 0 or today_total >= max_day:
            report.bump_skip("daily_budget")
            return False
        if max_week <= 0 or proj_week >= max_week:
            report.bump_skip("weekly_project_budget")
            return False

    return True
