"""5 триггеров «критической массы» и загрузка данных для проактивных инсайтов.

Выделено из ``core/proactive_insights.py`` при декомпозиции v0.8.0.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from kb_agent.config import AppConfig
from kb_agent.core.proactive_insights.types import (
    TriggerCandidate,
    _compute_fingerprint,
    _compute_trigger_score,
    _cosine_blobs,
    _has_risk_signal,
    _lexical_similarity,
    _note_text,
    _similarity_note_to_text,
    _tokens,
    embed_text_blob,
)
from kb_agent.storage.proactive import build_project_embedding_text
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.proactive_insights.triggers")


class TriggerContext:
    """Контекст Фазы 1: загрузка заметок и вычисление кандидатов по 5 триггерам."""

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

    # ------------------------------------------------------------ embeddings

    def embed_text_blob(self, text: str) -> bytes | None:
        return embed_text_blob(self.embedding_engine, text)

    def ensure_project_embedding(self, project: dict[str, Any]) -> bytes | None:
        if project.get("embedding_blob"):
            return bytes(project["embedding_blob"])
        blob = self.embed_text_blob(build_project_embedding_text(project))
        if blob is not None:
            self.state.proactive.upsert_project(
                slug=project["slug"],
                title=project["title"],
                goal=project["goal"],
                chosen_approach=project["chosen_approach"],
                known_risks=project["known_risks"],
                open_questions=project["open_questions"],
                constraints=project["constraints"],
                key_entities=project["key_entities"],
                related_topics=project["related_topics"],
                priority=project["priority"],
                sensitivity_threshold=project["sensitivity_threshold"],
                cooldown_days=project["cooldown_days"],
                status=project["status"],
                embedding_blob=blob,
            )
        return blob

    # -------------------------------------------------------- profile seeding

    def maybe_seed_from_profile(self) -> None:
        try:
            import yaml

            profile_path = self.config.profile_file
            if not profile_path.exists():
                return
            data = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict):
                return
            user = data.get("user", data) if isinstance(data.get("user"), dict) else data
            goals = user.get("active_goals") or user.get("goals") or []
            if not goals:
                goal = user.get("goal")
                if goal:
                    goals = [goal]
            if isinstance(goals, str):
                goals = [goals]
            if isinstance(goals, list) and goals:
                self.state.proactive.seed_projects_from_goals([str(g) for g in goals])
        except Exception as exc:  # noqa: BLE001
            logger.debug("Мягкий seed проектов из user_profile.yaml пропущен: %s", exc)

    # ------------------------------------------------------------ data loading

    def load_public_notes(self) -> list[dict[str, Any]]:
        """Загружает только не-приватные, не-архивные заметки из разрешённых источников."""
        conn = self.state.connect()
        rows = conn.execute(
            """
            SELECT n.note_id, n.title, n.topic, n.tags, n.source_id,
                   n.content, n.key_claims, n.confidence,
                   n.created_at, n.updated_at,
                   ne.embedding_blob
            FROM notes n
            LEFT JOIN note_embeddings ne ON ne.note_id = n.note_id
            WHERE COALESCE(n.is_private, 0) = 0
              AND COALESCE(n.is_archived, 0) = 0
            ORDER BY n.created_at DESC
            """
        ).fetchall()
        notes: list[dict[str, Any]] = []
        for r in rows:
            sid = r["source_id"]
            if (
                self.llm is not None
                and hasattr(self.llm, "is_source_excluded")
                and self.llm.is_source_excluded(sid)
            ):
                continue
            notes.append(
                {
                    "note_id": str(r["note_id"]),
                    "title": str(r["title"] or ""),
                    "topic": str(r["topic"] or ""),
                    "tags": str(r["tags"] or ""),
                    "source_id": sid,
                    "content": str(r["content"] or ""),
                    "key_claims": str(r["key_claims"] or ""),
                    "confidence": float(r["confidence"]) if r["confidence"] is not None else None,
                    "created_at": str(r["created_at"] or ""),
                    "updated_at": str(r["updated_at"] or ""),
                    "embedding_blob": bytes(r["embedding_blob"]) if r["embedding_blob"] else None,
                }
            )
        return notes

    def load_note_entities_map(self) -> dict[str, set[str]]:
        """Возвращает {note_id: set(normalized entity names and aliases)}."""
        conn = self.state.connect()
        mapping: dict[str, set[str]] = {}
        try:
            rows = conn.execute(
                """
                SELECT ne.note_id, LOWER(e.name) AS ename
                FROM note_entities ne
                JOIN entities e ON e.id = ne.entity_id
                """
            ).fetchall()
            for r in rows:
                mapping.setdefault(str(r["note_id"]), set()).add(str(r["ename"]).strip())
        except Exception as exc:  # noqa: BLE001
            logger.debug("Не удалось загрузить сущности для карты «проект–сущность»: %s", exc)

        try:
            alias_rows = conn.execute(
                """
                SELECT ne.note_id, LOWER(ea.alias_norm) AS aname
                FROM note_entities ne
                JOIN entity_aliases ea ON ea.canonical_entity_id = ne.entity_id
                """
            ).fetchall()
            for r in alias_rows:
                mapping.setdefault(str(r["note_id"]), set()).add(str(r["aname"]).strip())
        except Exception as exc:  # noqa: BLE001
            logger.debug("Не удалось загрузить aliases для карты «проект–сущность»: %s", exc)
        return mapping

    def load_contradiction_links(self) -> list[tuple[str, str]]:
        conn = self.state.connect()
        rows = conn.execute(
            """
            SELECT source_note_id, target_note_id
            FROM note_links
            WHERE link_type = 'contradicts'
            """
        ).fetchall()
        return [(str(r["source_note_id"]), str(r["target_note_id"])) for r in rows]

    def load_project_memory_note_ids(self, slug: str) -> set[str]:
        conn = self.state.connect()
        rows = conn.execute(
            """
            SELECT source_note_ids
            FROM agent_memories
            WHERE namespace = ? AND source_note_ids IS NOT NULL
            ORDER BY created_at DESC
            LIMIT 10
            """,
            (f"project/{slug}",),
        ).fetchall()
        note_ids: set[str] = set()
        for r in rows:
            raw = r["source_note_ids"]
            if not raw:
                continue
            try:
                parsed = json.loads(str(raw))
                if isinstance(parsed, list):
                    for nid in parsed:
                        if str(nid).strip():
                            note_ids.add(str(nid).strip())
            except (ValueError, TypeError):
                for part in str(raw).split(","):
                    if part.strip():
                        note_ids.add(part.strip())
        return note_ids

    def fts_matching_ids(self, query: str, limit: int = 30) -> set[str]:
        if not query.strip():
            return set()
        try:
            hits = self.state.search(query, limit=limit, include_private=False)
            return {str(h["note_id"]) for h in hits if h.get("note_id")}
        except Exception:  # noqa: BLE001
            return set()

    # ------------------------------------------------------------ relevance

    def note_text(self, note: dict[str, Any]) -> str:
        return _note_text(note)

    def similarity_note_to_text(
        self,
        note: dict[str, Any],
        target_text: str,
        target_blob: bytes | None,
    ) -> float:
        return _similarity_note_to_text(note, target_text, target_blob)

    # ---------------------------------------------------------- 5 triggers

    def eval_cluster_convergence(
        self,
        project: dict[str, Any],
        proj_blob: bytes | None,
        recent_notes: list[dict[str, Any]],
        entities_map: dict[str, set[str]],
        window_days: int,
        now: datetime,
    ) -> TriggerCandidate | None:
        proj_text = build_project_embedding_text(project)
        proj_entities = {e.lower().strip() for e in project["key_entities"] if e.strip()}
        fts_ids = (
            self.fts_matching_ids(f"{project['title']} {project['goal']}")
            if not proj_blob
            else set()
        )

        matched: list[tuple[dict[str, Any], float]] = []
        for note in recent_notes:
            nid = note["note_id"]
            cos = _cosine_blobs(note.get("embedding_blob"), proj_blob)
            entity_hit = bool(proj_entities & entities_map.get(nid, set()))
            if not entity_hit and proj_entities:
                note_low = self.note_text(note).lower()
                entity_hit = any(ent in note_low for ent in proj_entities)
            if cos is not None and cos >= 0.72:
                matched.append((note, cos))
            elif entity_hit:
                matched.append((note, max(cos or 0.0, 0.78)))
            elif proj_blob is None and (
                nid in fts_ids or _lexical_similarity(self.note_text(note), proj_text) >= 0.30
            ):
                lex = _lexical_similarity(self.note_text(note), proj_text)
                matched.append((note, max(0.74, lex)))

        if len(matched) < 3:
            return None
        unique_sources = {str(n.get("source_id") or n["note_id"]) for n, _ in matched}
        if len(unique_sources) < 2:
            return None

        matched.sort(key=lambda pair: pair[1], reverse=True)
        top = matched[:6]
        notes_sel = [n for n, _ in top]
        rels = [rel for _, rel in top]
        note_ids = [n["note_id"] for n in notes_sel]
        severity = "high" if (len(notes_sel) >= 4 or len(unique_sources) >= 3) else "medium"
        score = _compute_trigger_score(
            relevances=rels, notes=notes_sel, window_days=window_days, now=now
        )
        return TriggerCandidate(
            project=project,
            trigger_type="cluster_convergence",
            severity=severity,
            note_ids=note_ids,
            notes=notes_sel,
            trigger_score=score,
            evidence_fingerprint=_compute_fingerprint(
                project["project_id"], "cluster_convergence", note_ids
            ),
            reason=f"Сходимость: {len(notes_sel)} заметок из {len(unique_sources)} источников",
            bypasses_cooldown=False,
        )

    def eval_decision_contradiction(
        self,
        project: dict[str, Any],
        proj_blob: bytes | None,
        all_notes: list[dict[str, Any]],
        recent_notes: list[dict[str, Any]],
        contradictions: list[tuple[str, str]],
        window_days: int,
        now: datetime,
    ) -> TriggerCandidate | None:
        if not contradictions:
            return None
        mem_note_ids = self.load_project_memory_note_ids(project["slug"])

        # Топ-5 базовых заметок проекта (в качестве опорных)
        proj_text = build_project_embedding_text(project)
        scored_base: list[tuple[str, float]] = []
        for n in all_notes:
            sim = self.similarity_note_to_text(n, proj_text, proj_blob)
            if sim >= 0.40:
                scored_base.append((n["note_id"], sim))
        scored_base.sort(key=lambda x: x[1], reverse=True)
        anchor_ids = mem_note_ids | {nid for nid, _ in scored_base[:5]}
        if not anchor_ids:
            return None

        notes_by_id = {n["note_id"]: n for n in all_notes}
        recent_ids = {n["note_id"] for n in recent_notes}
        evidence: list[dict[str, Any]] = []
        seen: set[str] = set()
        for src_id, tgt_id in contradictions:
            pair: tuple[str, str] | None = None
            if src_id in recent_ids and tgt_id in anchor_ids:
                pair = (src_id, tgt_id)
            elif tgt_id in recent_ids and src_id in anchor_ids:
                pair = (tgt_id, src_id)
            if pair is None:
                continue
            new_note = notes_by_id.get(pair[0])
            old_note = notes_by_id.get(pair[1])
            if new_note is None or old_note is None:
                continue
            conf = float(new_note["confidence"]) if new_note.get("confidence") is not None else 0.0
            if conf < 0.75:
                continue
            for item in (new_note, old_note):
                if item["note_id"] not in seen:
                    seen.add(item["note_id"])
                    evidence.append(item)

        if not evidence:
            return None
        evidence = evidence[:6]
        note_ids = [n["note_id"] for n in evidence]
        score = _compute_trigger_score(
            relevances=[0.90] * len(evidence),
            notes=evidence,
            window_days=window_days,
            now=now,
        )
        return TriggerCandidate(
            project=project,
            trigger_type="decision_contradiction",
            severity="urgent",
            note_ids=note_ids,
            notes=evidence,
            trigger_score=score,
            evidence_fingerprint=_compute_fingerprint(
                project["project_id"], "decision_contradiction", note_ids
            ),
            reason="Обнаружено противоречие с базовыми заметками/решениями проекта",
            bypasses_cooldown=True,
        )

    def eval_blind_spot_risk(
        self,
        project: dict[str, Any],
        recent_notes: list[dict[str, Any]],
        entities_map: dict[str, set[str]],
        window_days: int,
        now: datetime,
    ) -> TriggerCandidate | None:
        approaches: list[str] = project.get("chosen_approach") or []
        if not approaches:
            return None

        approach_text = " ".join(approaches)
        approach_blob = self.embed_text_blob(approach_text)
        approach_tokens = _tokens(approach_text)

        known_risks: list[str] = project.get("known_risks") or []
        known_risk_blobs = [self.embed_text_blob(r) for r in known_risks]

        matched: list[tuple[dict[str, Any], float]] = []
        for note in recent_notes:
            conf = float(note["confidence"]) if note.get("confidence") is not None else 0.0
            if conf < 0.72:
                continue
            if not _has_risk_signal(note):
                continue

            # 1. Совпадение с выбранным путём (chosen_approach)
            cos_approach = _cosine_blobs(note.get("embedding_blob"), approach_blob)
            note_text = self.note_text(note)
            note_tokens = _tokens(note_text)
            note_ents = entities_map.get(note["note_id"], set())
            approach_low = approach_text.lower()
            ent_overlap = any(e in approach_low for e in note_ents if len(e) >= 3)
            token_overlap = len(approach_tokens & note_tokens)
            lex_sim = _lexical_similarity(note_text, approach_text)

            approach_match = False
            rel_score = 0.0
            if cos_approach is not None and cos_approach >= 0.76:
                approach_match = True
                rel_score = cos_approach
            elif ent_overlap or (token_overlap >= 2 and lex_sim >= 0.20) or lex_sim >= 0.30:
                approach_match = True
                rel_score = max(cos_approach or 0.0, min(0.92, 0.76 + lex_sim * 0.25))

            if not approach_match:
                continue

            # 2. Проверка, что риск ещё НЕ покрыт known_risks
            already_covered = False
            for risk_text, risk_blob in zip(known_risks, known_risk_blobs):
                cos_risk = _cosine_blobs(note.get("embedding_blob"), risk_blob)
                if cos_risk is not None and cos_risk >= 0.78:
                    already_covered = True
                    break
                risk_tokens = _tokens(risk_text)
                if risk_tokens:
                    overlap_ratio = len(risk_tokens & note_tokens) / float(len(risk_tokens))
                    if overlap_ratio >= 0.60 or _lexical_similarity(note_text, risk_text) >= 0.45:
                        already_covered = True
                        break
            if already_covered:
                continue

            matched.append((note, rel_score))

        if not matched:
            return None

        matched.sort(key=lambda pair: pair[1], reverse=True)
        top = matched[:6]
        notes_sel = [n for n, _ in top]
        rels = [rel for _, rel in top]
        note_ids = [n["note_id"] for n in notes_sel]
        unique_sources = {str(n.get("source_id") or n["note_id"]) for n in notes_sel}
        severity = "urgent" if len(unique_sources) >= 2 else "high"
        score = _compute_trigger_score(
            relevances=rels, notes=notes_sel, window_days=window_days, now=now
        )
        return TriggerCandidate(
            project=project,
            trigger_type="blind_spot_risk",
            severity=severity,
            note_ids=note_ids,
            notes=notes_sel,
            trigger_score=score,
            evidence_fingerprint=_compute_fingerprint(
                project["project_id"], "blind_spot_risk", note_ids
            ),
            reason=f"Обнаружен непокрытый риск выбранного пути ({len(unique_sources)} ист.)",
            bypasses_cooldown=(severity == "urgent"),
        )

    def eval_cross_domain_bridge(
        self,
        project: dict[str, Any],
        recent_notes: list[dict[str, Any]],
        window_days: int,
        now: datetime,
    ) -> TriggerCandidate | None:
        questions: list[str] = project.get("open_questions") or []
        if not questions:
            return None
        related_topics = {
            t.lower().strip() for t in (project.get("related_topics") or []) if t.strip()
        }
        q_blobs = [self.embed_text_blob(q) for q in questions]

        best_notes: list[tuple[dict[str, Any], float]] = []
        for note in recent_notes:
            note_topic = str(note.get("topic") or "").lower().strip()
            if not note_topic or (related_topics and note_topic in related_topics):
                continue
            conf = float(note["confidence"]) if note.get("confidence") is not None else 0.0
            if conf < 0.70:
                continue
            if not str(note.get("key_claims") or "").strip():
                continue

            best_sim = 0.0
            for q_text, q_blob in zip(questions, q_blobs):
                cos = _cosine_blobs(note.get("embedding_blob"), q_blob)
                if cos is not None:
                    best_sim = max(best_sim, cos)
                else:
                    lex = _lexical_similarity(self.note_text(note), q_text)
                    if lex >= 0.30:
                        best_sim = max(best_sim, min(0.92, 0.78 + lex * 0.2))
            if best_sim >= 0.78:
                best_notes.append((note, best_sim))

        if not best_notes:
            return None

        best_notes.sort(key=lambda pair: pair[1], reverse=True)
        top = best_notes[:4]
        notes_sel = [n for n, _ in top]
        rels = [rel for _, rel in top]
        note_ids = [n["note_id"] for n in notes_sel]
        score = _compute_trigger_score(
            relevances=rels, notes=notes_sel, window_days=window_days, now=now
        )
        return TriggerCandidate(
            project=project,
            trigger_type="cross_domain_bridge",
            severity="high",
            note_ids=note_ids,
            notes=notes_sel,
            trigger_score=score,
            evidence_fingerprint=_compute_fingerprint(
                project["project_id"], "cross_domain_bridge", note_ids
            ),
            reason="Найдена межпредметная связь с открытым вопросом проекта",
            bypasses_cooldown=False,
        )

    def eval_gap_closure(
        self,
        project: dict[str, Any],
        all_notes: list[dict[str, Any]],
        recent_notes: list[dict[str, Any]],
        window_days: int,
        now: datetime,
    ) -> TriggerCandidate | None:
        questions: list[str] = project.get("open_questions") or []
        if not questions:
            return None
        recent_ids = {n["note_id"] for n in recent_notes}
        older_notes = [n for n in all_notes if n["note_id"] not in recent_ids]

        for q_text in questions:
            q_blob = self.embed_text_blob(q_text)
            fts_ids = self.fts_matching_ids(q_text) if q_blob is None else set()

            def _matches(
                note: dict[str, Any],
                q_blob: bytes | None = q_blob,
                fts_ids: set[str] = fts_ids,
                q_text: str = q_text,
            ) -> float:
                cos = _cosine_blobs(note.get("embedding_blob"), q_blob)
                if cos is not None:
                    return cos if cos >= 0.70 else 0.0
                if note["note_id"] in fts_ids:
                    return 0.75
                lex = _lexical_similarity(self.note_text(note), q_text)
                return min(0.88, 0.70 + lex * 0.25) if lex >= 0.30 else 0.0

            old_hits = sum(1 for n in older_notes if _matches(n) > 0.0)
            if old_hits >= 2:
                continue

            new_hits: list[tuple[dict[str, Any], float]] = []
            for n in recent_notes:
                conf = float(n["confidence"]) if n.get("confidence") is not None else 0.0
                if conf < 0.70:
                    continue
                rel = _matches(n)
                if rel > 0.0:
                    new_hits.append((n, rel))

            if len(new_hits) >= 2:
                new_hits.sort(key=lambda pair: pair[1], reverse=True)
                top = new_hits[:6]
                notes_sel = [n for n, _ in top]
                rels = [rel for _, rel in top]
                note_ids = [n["note_id"] for n in notes_sel]
                score = _compute_trigger_score(
                    relevances=rels, notes=notes_sel, window_days=window_days, now=now
                )
                return TriggerCandidate(
                    project=project,
                    trigger_type="gap_closure",
                    severity="medium",
                    note_ids=note_ids,
                    notes=notes_sel,
                    trigger_score=score,
                    evidence_fingerprint=_compute_fingerprint(
                        project["project_id"], "gap_closure", note_ids
                    ),
                    reason=f"Закрытие пробела по вопросу: {q_text[:60]}",
                    bypasses_cooldown=False,
                )
        return None

    # ------------------------------------------------------------ aggregate

    def evaluate_project(
        self,
        project: dict[str, Any],
        *,
        all_notes: list[dict[str, Any]],
        recent_notes: list[dict[str, Any]],
        entities_map: dict[str, set[str]],
        contradictions: list[tuple[str, str]],
        enabled_triggers: set[str],
        window_days: int,
        now: datetime,
    ) -> list[TriggerCandidate]:
        """Вычисляет кандидатов по всем включённым триггерам для одного проекта."""
        candidates: list[TriggerCandidate] = []
        proj_blob = self.ensure_project_embedding(project)

        if "decision_contradiction" in enabled_triggers:
            cand = self.eval_decision_contradiction(
                project, proj_blob, all_notes, recent_notes, contradictions, window_days, now
            )
            if cand is not None:
                candidates.append(cand)

        if "blind_spot_risk" in enabled_triggers:
            cand = self.eval_blind_spot_risk(project, recent_notes, entities_map, window_days, now)
            if cand is not None:
                candidates.append(cand)

        if "cluster_convergence" in enabled_triggers:
            cand = self.eval_cluster_convergence(
                project, proj_blob, recent_notes, entities_map, window_days, now
            )
            if cand is not None:
                candidates.append(cand)

        if "cross_domain_bridge" in enabled_triggers:
            cand = self.eval_cross_domain_bridge(project, recent_notes, window_days, now)
            if cand is not None:
                candidates.append(cand)

        if "gap_closure" in enabled_triggers:
            cand = self.eval_gap_closure(project, all_notes, recent_notes, window_days, now)
            if cand is not None:
                candidates.append(cand)

        return candidates
