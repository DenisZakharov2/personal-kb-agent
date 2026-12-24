"""Движок проактивных авто-инсайтов (v0.7.0, декомпозирован в v0.8.0).

Пакет состоит из:
- ``types.py`` — модели ``ProactiveInsightDraft``/``TriggerCandidate``/``ScanReport``
  и общие чистые помощники;
- ``triggers.py`` — загрузка данных и 5 триггеров Фазы 1;
- ``budget.py`` — порог, fingerprint-дедупликация, cooldown и бюджет частоты;
- ``synthesizer.py`` — LLM-синтез и Novelty Gate Фазы 2;
- ``engine.py`` — оркестратор ``ProactiveInsightEngine``.

Публичный импорт ``from kb_agent.core.proactive_insights import
ProactiveInsightEngine`` сохранён.
"""

from __future__ import annotations

from kb_agent.core.proactive_insights.engine import ProactiveInsightEngine
from kb_agent.core.proactive_insights.types import (
    _RISK_MARKERS,
    _TOKEN_RE,
    ProactiveInsightDraft,
    ScanReport,
    TriggerCandidate,
    _compute_fingerprint,
    _compute_trigger_score,
    _cosine_blobs,
    _has_risk_signal,
    _lexical_similarity,
    _note_text,
    _parse_dt,
    _similarity_note_to_text,
    _tokens,
    _wrap_untrusted_note,
)

__all__ = [
    "_RISK_MARKERS",
    "_TOKEN_RE",
    "ProactiveInsightDraft",
    "ProactiveInsightEngine",
    "ScanReport",
    "TriggerCandidate",
    "_compute_fingerprint",
    "_compute_trigger_score",
    "_cosine_blobs",
    "_has_risk_signal",
    "_lexical_similarity",
    "_note_text",
    "_parse_dt",
    "_similarity_note_to_text",
    "_tokens",
    "_wrap_untrusted_note",
]
