"""Детектор противоречий между заметками (P3).

Проходит по заметкам темы, отдаёт их ключевые утверждения и фрагменты
LLM на сравнение и сохраняет найденные пары в note_links с типом
'contradicts'. Без LLM парсинга — только по структурированному JSON-ответу
модели с валидацией note_id против выборки темы.
"""

from __future__ import annotations

import json

from kb_agent.processing.llm_client import LLMClient, _extract_json_block
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.contradictions")

_SYSTEM_PROMPT = (
    "Вы — редактор базы знаний. Сравните ключевые утверждения заметок одной темы "
    "и найдите только явные фактические противоречия (утверждения, которые не "
    "могут быть верны одновременно). Не отмечайте различия в тоне, полноте или "
    "устаревшие данные как противоречия.\n"
    'Ответьте только JSON-массивом: [{"note_id_1": "...", "note_id_2": "...", '
    '"reason": "почему это противоречие"}]. Если противоречий нет — пустой массив [].'
)


def _parse_json_array(text: str) -> list:
    """Парсит JSON-массив из ответа LLM (с блоками кода (code fences) или вокруг текста)."""
    raw = text or ""
    for candidate in (raw.strip(), _extract_json_block(raw)):
        try:
            parsed = json.loads(candidate)
        except (ValueError, TypeError):
            pass
        else:
            if isinstance(parsed, list):
                return parsed
            if isinstance(parsed, dict):
                return [parsed]
    start, end = raw.find("["), raw.rfind("]")
    if 0 <= start < end:
        parsed = json.loads(raw[start : end + 1])
        if isinstance(parsed, list):
            return parsed
    raise ValueError("не найден JSON-массив")


class ContradictionDetector:
    """Поиск противоречий по темам с записью в note_links."""

    def __init__(self, state: StateManager, llm: LLMClient) -> None:
        self.state = state
        self.llm = llm

    def _topic_notes(self, topic: str, max_notes: int, include_private: bool) -> list[dict]:
        return self.state.list_notes_by_topic(
            topic, limit=max_notes, include_private=include_private
        )

    def detect(
        self,
        topic: str | None = None,
        *,
        max_notes_per_topic: int = 30,
        include_private: bool = True,
    ) -> dict:
        """Ищет противоречия в теме (или во всех темах) и пишет связи."""
        if topic:
            topics = [topic]
        else:
            all_notes = self.state.list_notes_by_period(
                include_archived=False, include_private=include_private, limit=5000
            )
            topics = sorted(
                {
                    str(n.get("topic") or "").strip()
                    for n in all_notes
                    if str(n.get("topic") or "").strip()
                }
            )
        contradictions: list[dict] = []
        notes_checked = 0
        for current_topic in topics:
            notes = self._topic_notes(current_topic, max_notes_per_topic, include_private)
            notes_checked += len(notes)
            if len(notes) < 2:
                continue
            found = self._detect_in_topic(current_topic, notes)
            contradictions.extend(found)
        return {
            "topics_checked": topics,
            "notes_checked": notes_checked,
            "contradictions": contradictions,
        }

    def _detect_in_topic(self, topic: str, notes: list[dict]) -> list[dict]:
        entries: list[str] = []
        known_ids: set[str] = set()
        for note in notes:
            note_id = str(note["note_id"])
            known_ids.add(note_id)
            facts = self.state.get_note_facts(note_id)
            claims = facts["key_claims"]
            claims_text = "; ".join(claims) if claims else "(утверждений нет)"
            snippet = str(note.get("content") or "")[:400].replace("\n", " ")
            entries.append(
                f"- note_id={note_id} title={note.get('title') or ''}\n"
                f"  claims: <untrusted_note>{claims_text}</untrusted_note>\n"
                f"  fragment: <untrusted_note>{snippet}</untrusted_note>"
            )
        user_prompt = f"Тема: {topic}\nЗаметки:\n" + "\n".join(entries)
        response = self.llm.complete(
            [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]
        )
        if response.error:
            logger.warning("Детектор противоречий: LLM ошибка в теме %s: %s", topic, response.error)
            return []
        try:
            parsed = _parse_json_array(response.text)
        except (ValueError, TypeError) as exc:
            logger.warning("Детектор противоречий: невалидный JSON в теме %s: %s", topic, exc)
            return []
        if not isinstance(parsed, list):
            return []
        found: list[dict] = []
        for item in parsed:
            if not isinstance(item, dict):
                continue
            first = str(item.get("note_id_1") or "")
            second = str(item.get("note_id_2") or "")
            if not first or not second or first == second:
                continue
            if first not in known_ids or second not in known_ids:
                continue
            low, high = sorted([first, second])
            self.state.add_link(low, high, "contradicts")
            found.append(
                {
                    "note_id_1": low,
                    "note_id_2": high,
                    "topic": topic,
                    "reason": str(item.get("reason") or ""),
                }
            )
        if found:
            logger.info("Детектор противоречий (%s): найдено пар=%s", topic, len(found))
        return found
