"""Фаза 2: LLM-синтез инсайта и Novelty Gate.

Выделено из ``core/proactive_insights.py`` при декомпозиции v0.8.0.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from kb_agent.config import AppConfig, get_prompt_text
from kb_agent.core.proactive_insights.types import (
    ProactiveInsightDraft,
    TriggerCandidate,
    _lexical_similarity,
    _wrap_untrusted_note,
    embed_text_blob,
)
from kb_agent.storage.state import StateManager
from kb_agent.utils.language import detect_language
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.vector_math import cosine_scores_matrix, unpack_vector

logger = setup_logger("kb_agent.core.proactive_insights.synthesizer")


def synthesize(
    config: AppConfig,
    llm: Any,
    cand: TriggerCandidate,
) -> ProactiveInsightDraft | None:
    """Просит LLM сформулировать инсайт по кандидату и валидирует JSON-ответ."""
    from kb_agent.processing.llm_client import _extract_json_block

    proj = cand.project
    notes_block = "\n\n".join(_wrap_untrusted_note(n) for n in cand.notes)
    lang = detect_language(f"{proj['title']} {proj['goal']} {notes_block}")
    prompt_name = (
        "proactive_insight_prompt_en.md" if lang == "en" else "proactive_insight_prompt.md"
    )
    system_prompt = get_prompt_text(prompt_name, config) or (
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

    response = llm.complete(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_payload},
        ],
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


def novelty_check(
    state: StateManager,
    config: AppConfig,
    embedding_engine: Any | None,
    project_id: str,
    title: str,
    statement: str,
) -> tuple[bool, float, bytes | None]:
    """Novelty Gate: отсекает смысловые дубли недавних инсайтов проекта."""
    draft_text = f"{title}\n{statement}"
    draft_blob = embed_text_blob(embedding_engine, draft_text)
    max_allowed = float(getattr(config, "proactive_novelty_max_sim", 0.85))

    max_sim = 0.0
    if draft_blob is not None:
        past_blobs = state.proactive.list_recent_project_embeddings(project_id, days=60)
        dim = len(draft_blob) // 4
        same_dim = [b for b in past_blobs if len(b) == len(draft_blob)]
        if same_dim and dim > 0:
            scores = cosine_scores_matrix(same_dim, unpack_vector(draft_blob), dim)
            if scores:
                max_sim = max(scores)
    else:
        # Fallback без эмбеддингов: сравнение по лексическому сходству с инсайтами за 60 дн.
        past = state.proactive.list_insights(status="all", limit=50, include_private=True)
        for item in past:
            if item["project_id"] != project_id:
                continue
            sim = _lexical_similarity(draft_text, f"{item['title']}\n{item['statement']}")
            max_sim = max(max_sim, sim)

    novelty_score = round(max(0.0, min(1.0, 1.0 - max_sim)), 4)
    return (max_sim < max_allowed), novelty_score, draft_blob
