"""Модели и общие чистые помощники проактивных авто-инсайтов.

Выделено из ``core/proactive_insights.py`` при декомпозиции v0.8.0.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from kb_agent.utils.vector_math import cosine_scores_matrix, pack_vector, unpack_vector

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
    from kb_agent.utils.prompt_security import wrap_untrusted_text

    note_id = str(note.get("note_id") or "")
    title = str(note.get("title") or note_id)
    source = str(note.get("source_id") or "unknown")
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
    return wrap_untrusted_text(
        inner, note_id, title=title, source=source, include_banner=False
    )


def _note_text(note: dict[str, Any]) -> str:
    return " ".join(
        [
            str(note.get("title") or ""),
            str(note.get("tags") or ""),
            str(note.get("key_claims") or ""),
            str(note.get("content") or "")[:800],
        ]
    )


def _similarity_note_to_text(
    note: dict[str, Any],
    target_text: str,
    target_blob: bytes | None,
) -> float:
    cos = _cosine_blobs(note.get("embedding_blob"), target_blob)
    if cos is not None:
        return cos
    return _lexical_similarity(_note_text(note), target_text)


def embed_text_blob(embedding_engine: Any | None, text: str) -> bytes | None:
    """Эмбеддинг текста в упакованный BLOB (или None при недоступности)."""
    if not text.strip() or embedding_engine is None:
        return None
    try:
        if hasattr(embedding_engine, "is_available") and not embedding_engine.is_available():
            return None
        res = embedding_engine.embed(text, is_query=False)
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
        from kb_agent.utils.logger import setup_logger

        setup_logger("kb_agent.core.proactive_insights").debug(
            "Эмбеддинг для проактивных инсайтов недоступен: %s", exc
        )
    return None
