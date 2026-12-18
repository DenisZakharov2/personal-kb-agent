"""Двигатель инсайтов базы знаний (Этап 3).

Выявляет повторяющиеся темы, связи между заметками и пробелы в покрытии тем
из профиля пользователя. Противоречия берутся из note_links (их заполняет
детектор kb-agent detect-contradictions).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from kb_agent.config import AppConfig
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.insights")


@dataclass
class Insight:
    """Один инсайт с доказательствами."""

    statement: str
    evidence_note_ids: list[str]
    link_type: str  # repeating_theme / contradiction / gap / connection
    confidence: str  # high / medium / low
    benefit: str


@dataclass
class InsightsResponse:
    """Список инсайтов."""

    insights: list[Insight] = field(default_factory=list)


class InsightsEngine:
    """Анализирует накопленные заметки и выявляет закономерности."""

    def __init__(self, config: AppConfig, state: StateManager) -> None:
        self.config = config
        self.state = state

    def get_insights(self, limit: int = 5, *, include_private: bool = True) -> InsightsResponse:
        """Возвращает инсайты: повторяющиеся темы, пробелы, связи."""
        insights: list[Insight] = []
        insights.extend(self._find_repeating_themes(include_private=include_private))
        insights.extend(self._find_gaps(include_private=include_private))
        insights.extend(self._find_contradictions(include_private=include_private))
        insights.extend(self._find_existing_links(include_private=include_private))
        return InsightsResponse(insights=insights[:limit])

    # ---- Вспомогательное ----

    def _tag_index(self, *, include_private: bool = True) -> dict[str, list[str]]:
        """tag -> список note_id (без архивных и, опционально, приватных)."""
        conn = self.state.connect()
        priv_clause = "" if include_private else "AND COALESCE(n.is_private, 0) = 0"
        rows = conn.execute(
            f"""
            SELECT f.note_id, f.tags
            FROM notes_fts f
            LEFT JOIN notes n ON n.note_id = f.note_id
            WHERE COALESCE(n.is_archived, 0) = 0 {priv_clause}
            """
        ).fetchall()
        index: dict[str, list[str]] = {}
        for row in rows:
            for tag in (row["tags"] or "").split(","):
                tag = tag.strip()
                if tag:
                    index.setdefault(tag.lower(), []).append(row["note_id"])
        return index

    def _profile_topics(self) -> list[str]:
        """Темы из профиля пользователя (секция user)."""
        path = Path(self.config.profile_file)
        if not path.exists():
            return []
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось прочитать профиль: %s", exc)
            return []
        user = data.get("user", {}) if isinstance(data, dict) else {}
        topics = user.get("topics") or []
        if isinstance(topics, str):
            topics = [t.strip() for t in topics.split(",") if t.strip()]
        return [str(topic).strip() for topic in topics if str(topic).strip()]

    # ---- Типы инсайтов ----

    def _find_repeating_themes(
        self, max_insights: int = 10, *, include_private: bool = True
    ) -> list[Insight]:
        """Находит теги, которые встречаются в нескольких заметках."""
        insights: list[Insight] = []
        for tag, note_ids in sorted(
            self._tag_index(include_private=include_private).items(), key=lambda kv: -len(kv[1])
        ):
            if len(note_ids) < 2:
                # Список отсортирован по убыванию: дальше только одиночные теги
                break
            insights.append(
                Insight(
                    statement=f"Тема «{tag}» повторяется в заметках: {len(note_ids)}",
                    evidence_note_ids=note_ids[:10],
                    link_type="repeating_theme",
                    confidence="high" if len(note_ids) >= 3 else "medium",
                    benefit="Материалы по теме можно собрать в подборку или цикл",
                )
            )
            if len(insights) >= max_insights:
                break
        return insights

    def _find_gaps(self, *, include_private: bool = True) -> list[Insight]:
        """Темы из профиля, по которым в базе ещё нет материалов (через FTS5 count без загрузки всей БД)."""
        topics = self._profile_topics()
        if not topics:
            return []

        insights: list[Insight] = []
        for topic in topics:
            if self.state.count(topic, include_archived=False, include_private=include_private) > 0:
                continue
            insights.append(
                Insight(
                    statement=f"По теме «{topic}» из профиля ещё нет материалов",
                    evidence_note_ids=[],
                    link_type="gap",
                    confidence="high",
                    benefit="Подсказывает, какие источники стоит добавить",
                )
            )
        return insights

    def _find_contradictions(self, *, include_private: bool = True) -> list[Insight]:
        """Противоречия из note_links (заполняет kb-agent detect-contradictions)."""
        conn = self.state.connect()
        rows = conn.execute(
            """
            SELECT l.source_note_id, l.target_note_id,
                   n1.title AS title_1, n2.title AS title_2
            FROM note_links l
            LEFT JOIN notes n1 ON n1.note_id = l.source_note_id
            LEFT JOIN notes n2 ON n2.note_id = l.target_note_id
            WHERE l.link_type = 'contradicts'
            ORDER BY l.source_note_id, l.target_note_id
            LIMIT 10
            """
        ).fetchall()
        return [
            Insight(
                statement=(
                    f"Возможное противоречие: «{row['title_1'] or row['source_note_id']}» "
                    f"↔ «{row['title_2'] or row['target_note_id']}»"
                ),
                evidence_note_ids=[row["source_note_id"], row["target_note_id"]],
                link_type="contradiction",
                confidence="medium",
                benefit="Стоит проверить, какая из заметок актуальнее",
            )
            for row in rows
        ]

    def _find_existing_links(self, *, include_private: bool = True) -> list[Insight]:
        """Находит существующие связи между заметками в note_links."""
        insights: list[Insight] = []
        conn = self.state.connect()
        rows = conn.execute(
            """
            SELECT source_note_id, target_note_id, link_type
            FROM note_links
            LIMIT 10
            """
        ).fetchall()
        for row in rows:
            insights.append(
                Insight(
                    statement=f"Заметка {row['source_note_id']} связана с {row['target_note_id']} ({row['link_type']})",
                    evidence_note_ids=[row["source_note_id"], row["target_note_id"]],
                    link_type="connection",
                    confidence="high",
                    benefit="Помогает увидеть связь между материалами",
                )
            )
        return insights
