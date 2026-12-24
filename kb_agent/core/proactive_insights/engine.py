"""Оркестратор движка проактивных авто-инсайтов (v0.8.0).

``ProactiveInsightEngine`` связывает Фазу 1 (``triggers.py`` + ``budget.py``)
и Фазу 2 (``synthesizer.py``), сохраняя прежний публичный API и приватные
методы, используемые тестами/совместимостью.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from kb_agent.config import AppConfig
from kb_agent.core.proactive_insights import budget, synthesizer, triggers
from kb_agent.core.proactive_insights.types import (
    ProactiveInsightDraft,
    ScanReport,
    TriggerCandidate,
    _parse_dt,
    embed_text_blob,
)
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.proactive_insights")


class ProactiveInsightEngine:
    """Движок проактивных авто-инсайтов (5 триггеров + Novelty Gate + калибровка)."""

    def __init__(
        self,
        config: AppConfig,
        state: StateManager,
        llm: Any,
        embedding_engine: Any | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self.llm = llm
        self.embedding_engine = embedding_engine

    def _context(self) -> triggers.TriggerContext:
        return triggers.TriggerContext(self.config, self.state, self.llm, self.embedding_engine)

    # ---- Совместимость приватных методов (используются тестами/интеграциями) ----

    def _embed_text_blob(self, text: str) -> bytes | None:
        return embed_text_blob(self.embedding_engine, text)

    def _load_note_entities_map(self) -> dict[str, set[str]]:
        return self._context().load_note_entities_map()

    def _maybe_seed_from_profile(self) -> None:
        self._context().maybe_seed_from_profile()

    def _synthesize(self, cand: TriggerCandidate) -> ProactiveInsightDraft | None:
        return synthesizer.synthesize(self.config, self.llm, cand)

    def _novelty_check(
        self,
        project_id: str,
        title: str,
        statement: str,
    ) -> tuple[bool, float, bytes | None]:
        return synthesizer.novelty_check(
            self.state, self.config, self.embedding_engine, project_id, title, statement
        )

    # --------------------------------------------------------------- scan()

    def scan(
        self,
        *,
        project_slug: str | None = None,
        dry_run: bool = False,
    ) -> ScanReport:
        """Запускает сканирование 5 триггеров и (если не dry_run) синтез инсайтов."""
        if not getattr(self.config, "proactive_insights_enabled", True):
            return ScanReport(enabled=False, preset="off")

        settings = self.state.proactive.get_settings()
        if not settings["enabled"] or settings["preset"] == "off":
            return ScanReport(enabled=False, preset=settings["preset"])

        enabled_triggers = set(settings["enabled_triggers"])
        if not enabled_triggers:
            return ScanReport(enabled=True, preset=settings["preset"])

        context = self._context()
        context.maybe_seed_from_profile()
        if project_slug:
            proj = self.state.proactive.get_project_by_slug(project_slug)
            projects = [proj] if (proj and proj["status"] == "active") else []
        else:
            projects = self.state.proactive.list_projects(status="active")

        report = ScanReport(
            enabled=True,
            preset=settings["preset"],
            projects_scanned=len(projects),
        )
        if not projects:
            return report

        all_notes = context.load_public_notes()
        if not all_notes:
            return report

        now = datetime.now(timezone.utc)
        window_days = int(settings["window_days"])
        cutoff = now - timedelta(days=window_days)
        recent_notes = [
            n
            for n in all_notes
            if (_parse_dt(n.get("created_at") or n.get("updated_at")) or now) >= cutoff
        ]
        if not recent_notes:
            return report

        entities_map = context.load_note_entities_map()
        contradictions = (
            context.load_contradiction_links()
            if "decision_contradiction" in enabled_triggers
            else []
        )

        candidates: list[TriggerCandidate] = []
        for project in projects:
            candidates.extend(
                context.evaluate_project(
                    project,
                    all_notes=all_notes,
                    recent_notes=recent_notes,
                    entities_map=entities_map,
                    contradictions=contradictions,
                    enabled_triggers=enabled_triggers,
                    window_days=window_days,
                    now=now,
                )
            )

        # Сначала срочные, затем по убыванию trigger_score
        sev_rank = {"urgent": 0, "high": 1, "medium": 2}
        candidates.sort(key=lambda c: (sev_rank.get(c.severity, 9), -c.trigger_score))
        report.candidates_found = len(candidates)

        for cand in candidates:
            if not budget.passes_prefilter(self.state, cand, settings, now, report):
                continue

            if dry_run:
                report.dry_run_candidates.append(
                    {
                        "project_slug": cand.project["slug"],
                        "trigger_type": cand.trigger_type,
                        "severity": cand.severity,
                        "trigger_score": cand.trigger_score,
                        "note_ids": cand.note_ids,
                        "reason": cand.reason,
                    }
                )
                continue

            report.llm_calls += 1
            draft = self._synthesize(cand)
            if draft is None:
                report.bump_skip("llm_error")
                continue

            if not draft.should_notify or draft.self_utility_score < 0.65:
                report.bump_skip("llm_rejected")
                continue

            allowed_ids = set(cand.note_ids)
            valid_cited = [nid for nid in draft.cited_note_ids if nid in allowed_ids]
            min_citations = 2 if cand.trigger_type == "cluster_convergence" else 1
            if len(valid_cited) < min_citations:
                report.bump_skip("invalid_citations")
                continue

            is_novel, novelty_score, draft_blob = self._novelty_check(
                cand.project["project_id"], draft.title, draft.statement
            )
            if not is_novel:
                report.bump_skip("novelty_gate")
                continue

            utility_score = round(
                0.50 * float(draft.self_utility_score)
                + 0.30 * float(cand.trigger_score)
                + 0.20 * float(novelty_score),
                4,
            )
            created = self.state.proactive.create_insight_and_update_trigger(
                project_id=cand.project["project_id"],
                trigger_type=cand.trigger_type,
                severity=cand.severity,
                title=draft.title,
                statement=draft.statement,
                project_impact=draft.project_impact,
                recommended_action=draft.recommended_action,
                evidence_note_ids=valid_cited,
                evidence_fingerprint=cand.evidence_fingerprint,
                embedding_blob=draft_blob,
                trigger_score=cand.trigger_score,
                novelty_score=novelty_score,
                utility_score=utility_score,
            )
            report.created_insights.append(created)

        return report
