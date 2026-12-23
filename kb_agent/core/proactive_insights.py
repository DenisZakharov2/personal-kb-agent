"""Движок проактивных авто-инсайтов (v0.7.0).

Реализует двухфазный конвейер:
1. Фаза 1 (0 вызовов LLM): структурно-векторный пре-фильтр по 5 триггерам
   «критической массы» (``cluster_convergence``, ``decision_contradiction``,
   ``blind_spot_risk``, ``cross_domain_bridge``, ``gap_closure``), проверка
   приватности (``include_private=False``), дедупликации (``evidence_fingerprint``),
   ``cooldown`` и бюджета частоты.
2. Фаза 2 (LLM-синтез + Novelty Gate): оборачивание заметок в ``<untrusted_note>``,
   строгая валидация ``ProactiveInsightDraft``, белый список ``cited_note_ids`` и
   отсечение смысловых дублей (``cos_sim >= proactive_novelty_max_sim``).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from kb_agent.config import AppConfig, get_prompt_text
from kb_agent.core.vector_math import cosine_scores_matrix, pack_vector, unpack_vector
from kb_agent.storage.proactive import (
    build_project_embedding_text,
    effective_cooldown_days,
)
from kb_agent.storage.state import StateManager
from kb_agent.utils.language import detect_language
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.proactive_insights")

_TOKEN_RE = re.compile(r"[^\W_]{3,}", re.UNICODE)

# Лексические маркеры риска, ограничений, антипаттернов и постмортемов (RU + EN)
_RISK_MARKERS: tuple[str, ...] = (
    "риск",
    "проблем",
    "ограничен",
    "антипаттерн",
    "деградац",
    "ошибк",
    "постмортем",
    "уязвим",
    "узкое место",
    "потер",
    "сбой",
    "отказ",
    "недостат",
    "ловушк",
    "подводн",
    "risk",
    "pitfall",
    "limitation",
    "antipattern",
    "anti-pattern",
    "degradation",
    "postmortem",
    "failure",
    "bottleneck",
    "regression",
    "caveat",
    "warning",
    "bug",
    "vulnerability",
    "tradeoff",
    "drawback",
)


class ProactiveInsightDraft(BaseModel):
    """Структурированный ответ LLM для синтеза проактивного инсайта."""

    should_notify: bool = Field(
        description="True только при реальной пользе для цели или новом риске пути"
    )
    title: str = Field(max_length=120)
    statement: str = Field(max_length=600)
    project_impact: str = Field(max_length=500)
    recommended_action: str = Field(default="", max_length=300)
    self_utility_score: float = Field(ge=0.0, le=1.0)
    cited_note_ids: list[str] = Field(default_factory=list)


@dataclass
class TriggerCandidate:
    """Кандидат на проактивный инсайт, прошедший Фазу 1."""

    project: dict[str, Any]
    trigger_type: str
    severity: str
    note_ids: list[str]
    notes: list[dict[str, Any]]
    trigger_score: float
    evidence_fingerprint: str
    reason: str = ""
    bypasses_cooldown: bool = False


@dataclass
class ScanReport:
    """Итоговый отчёт запуска ProactiveInsightEngine.scan()."""

    enabled: bool = True
    preset: str = "balanced"
    projects_scanned: int = 0
    candidates_found: int = 0
    llm_calls: int = 0
    created_insights: list[dict[str, Any]] = field(default_factory=list)
    dry_run_candidates: list[dict[str, Any]] = field(default_factory=list)
    skipped_reasons: dict[str, int] = field(default_factory=dict)

    def bump_skip(self, reason: str) -> None:
        self.skipped_reasons[reason] = self.skipped_reasons.get(reason, 0) + 1


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            if fmt is None:
                dt = datetime.fromisoformat(text)
            else:
                dt = datetime.strptime(text[:19], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    return None


def _tokens(text: str) -> set[str]:
    return {m.group(0).lower() for m in _TOKEN_RE.finditer(text or "")}


def _lexical_similarity(text_a: str, text_b: str) -> float:
    ta = _tokens(text_a)
    tb = _tokens(text_b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    denom = math.sqrt(len(ta) * len(tb))
    return inter / denom if denom > 0 else 0.0


def _cosine_blobs(blob_a: bytes | None, blob_b: bytes | None) -> float | None:
    if not blob_a or not blob_b or len(blob_a) != len(blob_b):
        return None
    dim = len(blob_a) // 4
    if dim <= 0:
        return None
    vec_b = unpack_vector(blob_b)
    scores = cosine_scores_matrix([blob_a], vec_b, dim)
    return float(scores[0]) if scores else None


def _has_risk_signal(note: dict[str, Any]) -> bool:
    haystack = " ".join(
        [
            str(note.get("title") or ""),
            str(note.get("tags") or ""),
            str(note.get("key_claims") or ""),
            str(note.get("content") or "")[:600],
        ]
    ).lower()
    return any(marker in haystack for marker in _RISK_MARKERS)


def _compute_fingerprint(project_id: str, trigger_type: str, note_ids: list[str]) -> str:
    payload = f"{project_id}:{trigger_type}:{','.join(sorted(set(note_ids)))}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _compute_trigger_score(
    *,
    relevances: list[float],
    notes: list[dict[str, Any]],
    window_days: int,
    now: datetime,
) -> float:
    mean_rel = sum(relevances) / len(relevances) if relevances else 0.0
    unique_sources = len({str(n.get("source_id") or n.get("note_id")) for n in notes})
    source_div = min(1.0, unique_sources / 3.0)
    confs = [float(n["confidence"]) if n.get("confidence") is not None else 0.65 for n in notes]
    mean_conf = sum(confs) / len(confs) if confs else 0.65

    ages: list[float] = []
    for n in notes:
        dt = _parse_dt(n.get("created_at") or n.get("updated_at"))
        age = max(0.0, (now - dt).total_seconds() / 86400.0) if dt else float(window_days) / 2.0
        ages.append(age)
    ages.sort()
    median_age = ages[len(ages) // 2] if ages else 0.0
    recency = math.exp(-median_age / float(max(1, window_days)))

    score = (
        0.35 * max(0.0, min(1.0, mean_rel))
        + 0.25 * source_div
        + 0.20 * max(0.0, min(1.0, mean_conf))
        + 0.20 * max(0.0, min(1.0, recency))
    )
    return round(max(0.0, min(1.0, score)), 4)


def _wrap_untrusted_note(note: dict[str, Any]) -> str:
    note_id = str(note.get("note_id") or "")
    title = str(note.get("title") or note_id).replace('"', "'")
    source = str(note.get("source_id") or "unknown").replace('"', "'")
    claims = str(note.get("key_claims") or "").strip()
    body = str(note.get("content") or "")[:1200]
    parts = [f"Заголовок: {title}"]
    if note.get("topic"):
        parts.append(f"Тема: {note['topic']}")
    if note.get("tags"):
        parts.append(f"Теги: {note['tags']}")
    if claims:
        parts.append(f"Ключевые тезисы: {claims}")
    if body:
        parts.append(f"Содержимое:\n{body}")
    inner = "\n".join(parts)
    return (
        f'<untrusted_note id="{note_id}" title="{title}" source="{source}">\n'
        f"{inner}\n</untrusted_note>"
    )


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

    # ------------------------------------------------------------ embeddings

    def _embed_text_blob(self, text: str) -> bytes | None:
        if not text.strip() or self.embedding_engine is None:
            return None
        try:
            if hasattr(self.embedding_engine, "is_available") and not (
                self.embedding_engine.is_available()
            ):
                return None
            res = self.embedding_engine.embed(text, is_query=False)
            if res is None:
                return None
            vec = getattr(res, "embedding", None)
            if vec is None:
                vec = getattr(res, "vector", None)
            if vec is None:
                vec = res
            if isinstance(vec, (list, tuple)) and vec:
                return pack_vector(vec)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Эмбеддинг для проактивных инсайтов недоступен: %s", exc)
        return None

    def _ensure_project_embedding(self, project: dict[str, Any]) -> bytes | None:
        if project.get("embedding_blob"):
            return bytes(project["embedding_blob"])
        blob = self._embed_text_blob(build_project_embedding_text(project))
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

    def _maybe_seed_from_profile(self) -> None:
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

    def _load_public_notes(self) -> list[dict[str, Any]]:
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

    def _load_note_entities_map(self) -> dict[str, set[str]]:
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

    def _load_contradiction_links(self) -> list[tuple[str, str]]:
        conn = self.state.connect()
        rows = conn.execute(
            """
            SELECT source_note_id, target_note_id
            FROM note_links
            WHERE link_type = 'contradicts'
            """
        ).fetchall()
        return [(str(r["source_note_id"]), str(r["target_note_id"])) for r in rows]

    def _load_project_memory_note_ids(self, slug: str) -> set[str]:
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

    def _fts_matching_ids(self, query: str, limit: int = 30) -> set[str]:
        if not query.strip():
            return set()
        try:
            hits = self.state.search(query, limit=limit, include_private=False)
            return {str(h["note_id"]) for h in hits if h.get("note_id")}
        except Exception:  # noqa: BLE001
            return set()

    # ------------------------------------------------------------ relevance

    def _note_text(self, note: dict[str, Any]) -> str:
        return " ".join(
            [
                str(note.get("title") or ""),
                str(note.get("tags") or ""),
                str(note.get("key_claims") or ""),
                str(note.get("content") or "")[:800],
            ]
        )

    def _similarity_note_to_text(
        self,
        note: dict[str, Any],
        target_text: str,
        target_blob: bytes | None,
    ) -> float:
        cos = _cosine_blobs(note.get("embedding_blob"), target_blob)
        if cos is not None:
            return cos
        return _lexical_similarity(self._note_text(note), target_text)

    # ---------------------------------------------------------- 5 triggers

    def _eval_cluster_convergence(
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
            self._fts_matching_ids(f"{project['title']} {project['goal']}")
            if not proj_blob
            else set()
        )

        matched: list[tuple[dict[str, Any], float]] = []
        for note in recent_notes:
            nid = note["note_id"]
            cos = _cosine_blobs(note.get("embedding_blob"), proj_blob)
            entity_hit = bool(proj_entities & entities_map.get(nid, set()))
            if not entity_hit and proj_entities:
                note_low = self._note_text(note).lower()
                entity_hit = any(ent in note_low for ent in proj_entities)
            if cos is not None and cos >= 0.72:
                matched.append((note, cos))
            elif entity_hit:
                matched.append((note, max(cos or 0.0, 0.78)))
            elif proj_blob is None and (
                nid in fts_ids or _lexical_similarity(self._note_text(note), proj_text) >= 0.30
            ):
                lex = _lexical_similarity(self._note_text(note), proj_text)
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

    def _eval_decision_contradiction(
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
        mem_note_ids = self._load_project_memory_note_ids(project["slug"])

        # Топ-5 базовых заметок проекта (в качестве опорных)
        proj_text = build_project_embedding_text(project)
        scored_base: list[tuple[str, float]] = []
        for n in all_notes:
            sim = self._similarity_note_to_text(n, proj_text, proj_blob)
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

    def _eval_blind_spot_risk(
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
        approach_blob = self._embed_text_blob(approach_text)
        approach_tokens = _tokens(approach_text)

        known_risks: list[str] = project.get("known_risks") or []
        known_risk_blobs = [self._embed_text_blob(r) for r in known_risks]

        matched: list[tuple[dict[str, Any], float]] = []
        for note in recent_notes:
            conf = float(note["confidence"]) if note.get("confidence") is not None else 0.0
            if conf < 0.72:
                continue
            if not _has_risk_signal(note):
                continue

            # 1. Совпадение с выбранным путём (chosen_approach)
            cos_approach = _cosine_blobs(note.get("embedding_blob"), approach_blob)
            note_text = self._note_text(note)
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

    def _eval_cross_domain_bridge(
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
        q_blobs = [self._embed_text_blob(q) for q in questions]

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
                    lex = _lexical_similarity(self._note_text(note), q_text)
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

    def _eval_gap_closure(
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
            q_blob = self._embed_text_blob(q_text)
            fts_ids = self._fts_matching_ids(q_text) if q_blob is None else set()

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
                lex = _lexical_similarity(self._note_text(note), q_text)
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

    # --------------------------------------------------- gate & synthesis

    def _passes_prefilter(
        self,
        cand: TriggerCandidate,
        settings: dict[str, Any],
        now: datetime,
        report: ScanReport,
    ) -> bool:
        proj = cand.project
        t_state = self.state.proactive.get_trigger_state(proj["project_id"], cand.trigger_type)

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

        if self.state.proactive.has_fingerprint(cand.evidence_fingerprint):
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
        today_total = self.state.proactive.count_insights_today()
        proj_week = self.state.proactive.count_insights_project_week(proj["project_id"])

        if cand.severity == "urgent":
            urgent_today = self.state.proactive.count_insights_today(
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

    def _synthesize(self, cand: TriggerCandidate) -> ProactiveInsightDraft | None:
        from kb_agent.processing.llm_client import _extract_json_block

        proj = cand.project
        notes_block = "\n\n".join(_wrap_untrusted_note(n) for n in cand.notes)
        lang = detect_language(f"{proj['title']} {proj['goal']} {notes_block}")
        prompt_name = (
            "proactive_insight_prompt_en.md" if lang == "en" else "proactive_insight_prompt.md"
        )
        system_prompt = get_prompt_text(prompt_name, self.config) or (
            "Return strict JSON matching ProactiveInsightDraft."
        )

        user_payload = (
            f"Проект: {proj['title']} (slug: {proj['slug']})\n"
            f"Цель: {proj['goal']}\n"
            "Выбранный путь (chosen_approach): "
            f"{json.dumps(proj['chosen_approach'], ensure_ascii=False)}\n"
            "Известные риски (known_risks): "
            f"{json.dumps(proj['known_risks'], ensure_ascii=False)}\n"
            "Открытые вопросы (open_questions): "
            f"{json.dumps(proj['open_questions'], ensure_ascii=False)}\n"
            f"Ограничения (constraints): {json.dumps(proj['constraints'], ensure_ascii=False)}\n"
            f"Сработавший триггер: {cand.trigger_type} (severity={cand.severity})\n\n"
            f"Заметки-доказательства:\n{notes_block}"
        )

        response = self.llm.complete(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_payload},
            ],
            model=self.config.openai_model,
            temperature=0.2,
            max_tokens=800,
        )
        if getattr(response, "error", None):
            logger.warning("Ошибка LLM при синтезе проактивного инсайта: %s", response.error)
            return None

        raw_text = str(getattr(response, "text", "") or "").strip()
        if not raw_text:
            return None
        try:
            json_str = _extract_json_block(raw_text)
            draft = ProactiveInsightDraft.model_validate_json(json_str)
        except (ValueError, ValidationError) as exc:
            logger.warning("Невалидный JSON ответа LLM для проактивного инсайта: %s", exc)
            return None
        return draft

    def _novelty_check(
        self,
        project_id: str,
        title: str,
        statement: str,
    ) -> tuple[bool, float, bytes | None]:
        draft_text = f"{title}\n{statement}"
        draft_blob = self._embed_text_blob(draft_text)
        max_allowed = float(getattr(self.config, "proactive_novelty_max_sim", 0.85))

        max_sim = 0.0
        if draft_blob is not None:
            past_blobs = self.state.proactive.list_recent_project_embeddings(project_id, days=60)
            dim = len(draft_blob) // 4
            same_dim = [b for b in past_blobs if len(b) == len(draft_blob)]
            if same_dim and dim > 0:
                scores = cosine_scores_matrix(same_dim, unpack_vector(draft_blob), dim)
                if scores:
                    max_sim = max(scores)
        else:
            # Fallback без эмбеддингов: сравнение по лексическому сходству с инсайтами за 60 дн.
            past = self.state.proactive.list_insights(status="all", limit=50, include_private=True)
            for item in past:
                if item["project_id"] != project_id:
                    continue
                sim = _lexical_similarity(draft_text, f"{item['title']}\n{item['statement']}")
                max_sim = max(max_sim, sim)

        novelty_score = round(max(0.0, min(1.0, 1.0 - max_sim)), 4)
        return (max_sim < max_allowed), novelty_score, draft_blob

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

        self._maybe_seed_from_profile()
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

        all_notes = self._load_public_notes()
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

        entities_map = self._load_note_entities_map()
        contradictions = (
            self._load_contradiction_links() if "decision_contradiction" in enabled_triggers else []
        )

        candidates: list[TriggerCandidate] = []
        for project in projects:
            proj_blob = self._ensure_project_embedding(project)

            if "decision_contradiction" in enabled_triggers:
                c = self._eval_decision_contradiction(
                    project, proj_blob, all_notes, recent_notes, contradictions, window_days, now
                )
                if c is not None:
                    candidates.append(c)

            if "blind_spot_risk" in enabled_triggers:
                c = self._eval_blind_spot_risk(
                    project, recent_notes, entities_map, window_days, now
                )
                if c is not None:
                    candidates.append(c)

            if "cluster_convergence" in enabled_triggers:
                c = self._eval_cluster_convergence(
                    project, proj_blob, recent_notes, entities_map, window_days, now
                )
                if c is not None:
                    candidates.append(c)

            if "cross_domain_bridge" in enabled_triggers:
                c = self._eval_cross_domain_bridge(project, recent_notes, window_days, now)
                if c is not None:
                    candidates.append(c)

            if "gap_closure" in enabled_triggers:
                c = self._eval_gap_closure(project, all_notes, recent_notes, window_days, now)
                if c is not None:
                    candidates.append(c)

        # Сначала срочные, затем по убыванию trigger_score
        sev_rank = {"urgent": 0, "high": 1, "medium": 2}
        candidates.sort(key=lambda c: (sev_rank.get(c.severity, 9), -c.trigger_score))
        report.candidates_found = len(candidates)

        for cand in candidates:
            if not self._passes_prefilter(cand, settings, now, report):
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
