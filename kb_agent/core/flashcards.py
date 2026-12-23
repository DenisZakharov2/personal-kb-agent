"""Экспорт карточек повторения (Трек D5, Active Recall).

Отбирает key_claims из заметок с confidence >= 0.8 (и/или оценкой feedback >= 4),
is_private=0, и формирует карточки вопрос-ответ для Anki (TSV) или Markdown
(совместимо с плагином Obsidian Spaced Repetition: Q::A + [[note_id|title]]).
"""

from __future__ import annotations

import csv
import io
from typing import Any

from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.flashcards")


def _extract_claims_from_note(note: dict[str, Any]) -> list[dict[str, Any]]:
    """Извлекает ключевые утверждения (key_claims) из заметки."""
    claims_raw = note.get("key_claims")
    if not claims_raw:
        return []
    if isinstance(claims_raw, str):
        try:
            import json

            parsed = json.loads(claims_raw)
            if isinstance(parsed, list):
                claims_raw = parsed
            else:
                return []
        except (ValueError, TypeError):
            return []
    if not isinstance(claims_raw, list):
        return []
    claims: list[dict[str, Any]] = []
    for item in claims_raw:
        if isinstance(item, str):
            claims.append({"claim": item, "confidence": None})
        elif isinstance(item, dict):
            claims.append(
                {
                    "claim": str(item.get("claim", "")),
                    "confidence": item.get("confidence"),
                }
            )
    return claims


def select_flashcards(
    state: StateManager,
    min_confidence: float = 0.8,
    min_feedback: int | None = 4,
    include_private: bool = False,
) -> list[dict[str, Any]]:
    """Отбирает карточки повторения из заметок.

    Критерии:
    - key_claims с confidence >= min_confidence
    - или feedback.score >= min_feedback
    - is_private=0 (если include_private=False)
    """
    conn = state.db.connect()
    priv_clause = "" if include_private else "AND COALESCE(n.is_private, 0) = 0"
    rows = conn.execute(
        f"""
        SELECT n.note_id, n.title, n.content, n.key_claims, n.confidence,
               AVG(f.score) AS avg_feedback
        FROM notes n
        LEFT JOIN feedback f ON f.note_id = n.note_id
        WHERE n.key_claims IS NOT NULL AND n.key_claims != ''
          {priv_clause}
        GROUP BY n.note_id
        ORDER BY n.created_at DESC
        """
    ).fetchall()

    cards: list[dict[str, Any]] = []
    for row in rows:
        note_id = str(row["note_id"])
        title = str(row["title"] or "")
        content = str(row["content"] or "")
        note_confidence = row["confidence"]
        avg_feedback = row["avg_feedback"]

        # Проверяем feedback оценку.
        feedback_ok = (
            min_feedback is not None and avg_feedback is not None and avg_feedback >= min_feedback
        )

        # Извлекаем claims.
        claims = _extract_claims_from_note(
            {"key_claims": row["key_claims"], "confidence": note_confidence}
        )

        for claim in claims:
            claim_confidence = claim.get("confidence")
            # confidence хранится на уровне notes.confidence; key_claims — list[str],
            # поэтому claim_confidence часто None — fallback на note_confidence.
            effective_conf = (
                claim_confidence if claim_confidence is not None else note_confidence
            )
            confidence_ok = effective_conf is not None and effective_conf >= min_confidence
            if confidence_ok or feedback_ok:
                cards.append(
                    {
                        "note_id": note_id,
                        "title": title,
                        "question": claim["claim"],
                        "answer": content[:200] + ("..." if len(content) > 200 else ""),
                        "confidence": effective_conf or note_confidence,
                        "source_note": f"[[{note_id}|{title}]]",
                    }
                )

    return cards


def export_anki(cards: list[dict[str, Any]]) -> str:
    """Экспорт в формат TSV для Anki (Front\\tBack\\tTags)."""
    output = io.StringIO()
    writer = csv.writer(output, delimiter="\t", quoting=csv.QUOTE_MINIMAL)
    for card in cards:
        front = card["question"]
        back = f"{card['answer']}\n\n{card['source_note']}"
        writer.writerow([front, back, "kb-agent"])
    return output.getvalue()


def export_markdown(cards: list[dict[str, Any]]) -> str:
    """Экспорт в формат Markdown для Obsidian Spaced Repetition (Q::A + [[id|title]])."""
    lines: list[str] = ["# Карточки повторения (kb-agent flashcards)", ""]
    for card in cards:
        lines.append(f"Q:: {card['question']}")
        lines.append(f"A:: {card['answer']}")
        lines.append(f"Source: {card['source_note']}")
        lines.append("")
    return "\n".join(lines)
