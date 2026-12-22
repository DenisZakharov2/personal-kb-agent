"""Entity Resolution — нормализация и дедупликация сущностей графа (Трек D3).

Позволяет привязывать разные варианты написания одной сущности
(OpenAI / Open AI / ОпенАИ) к одному canonical_entity_id, предотвращая
разрыв связей в графе знаний.
"""

from __future__ import annotations

import re
from typing import Any

from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.entity_resolution")

# Регулярка для нормализации: оставляем только буквы и цифры.
_NORM_RE = re.compile(r"[^\w\s]", re.UNICODE)


def normalize_entity_name(raw: str) -> str:
    """Нормализует имя сущности для поиска дублей.

    - strip()
    - схлопывание пробелов
    - casefold() (Unicode-aware lower)
    - удаление лишней пунктуации
    """
    name = raw.strip()
    name = re.sub(r"\s+", " ", name)  # схлопываем пробелы
    name = name.casefold()  # Unicode-aware lower
    name = _NORM_RE.sub("", name)  # убираем пунктуацию
    name = name.strip()
    return name


class EntityResolver:
    """Разрешение сущностей графа с поддержкой алиасов."""

    def __init__(self, state: StateManager) -> None:
        self.state = state

    # ------------------------------------------------------------------ resolve

    def resolve_entity(self, name: str, entity_type: str | None = None) -> int | None:
        """Возвращает canonical_entity_id для имени, создавая при необходимости.

        1. Нормализуем имя → alias_norm.
        2. Ищем alias_norm в entity_aliases → возвращаем canonical_entity_id.
        3. Ищем точное совпадение по name в entities → возвращаем id.
        4. Иначе создаём новую сущность → возвращаем новый id.
        """
        alias_norm = normalize_entity_name(name)
        if not alias_norm:
            return None

        conn = self.state.db.connect()

        # 1. Поиск по alias_norm.
        row = conn.execute(
            "SELECT canonical_entity_id FROM entity_aliases WHERE alias_norm = ?",
            (alias_norm,),
        ).fetchone()
        if row and row["canonical_entity_id"] is not None:
            return int(row["canonical_entity_id"])

        # 2. Поиск точного совпадения в entities.
        row = conn.execute(
            "SELECT id FROM entities WHERE name = ? LIMIT 1",
            (name,),
        ).fetchone()
        if row:
            eid = int(row["id"])
            # Добавляем алиас для будущих поисков.
            conn.execute(
                "INSERT OR IGNORE INTO entity_aliases (alias_norm, canonical_entity_id) VALUES (?, ?)",
                (alias_norm, eid),
            )
            conn.commit()
            return eid

        # 3. Создаём новую сущность.
        cursor = conn.execute(
            "INSERT INTO entities (name, type, canonical_name) VALUES (?, ?, ?)",
            (name, entity_type or "unknown", name),
        )
        last_row = cursor.lastrowid
        if last_row is None:
            raise RuntimeError("Не удалось создать сущность")
        eid = int(last_row)
        conn.execute(
            "INSERT OR IGNORE INTO entity_aliases (alias_norm, canonical_entity_id) VALUES (?, ?)",
            (alias_norm, eid),
        )
        conn.commit()
        return eid

    # ------------------------------------------------------------------ link

    def link_note_entity(
        self, note_id: str, entity_name: str, entity_type: str | None = None
    ) -> int | None:
        """Привязывает заметку к сущности (с созданием при необходимости)."""
        eid = self.resolve_entity(entity_name, entity_type)
        if eid is None:
            return None
        try:
            self.state.add_note_entity(note_id, eid)
        except Exception:  # pragma: no cover - защита от дублей
            logger.exception("Не удалось привязать сущность %s к заметке %s", entity_name, note_id)
        return eid

    # ------------------------------------------------------------------ deduplicate

    def find_duplicate_entities(
        self, threshold: float = 0.92, auto_threshold: float = 0.96
    ) -> dict[str, Any]:
        """Находит потенциальные дубли сущностей для слияния.

        Возвращает dict с ключами:
          - auto_merge: список пар (id1, id2, name1, name2, score) с score >= auto_threshold
          - review: список пар с threshold <= score < auto_threshold
        """
        conn = self.state.db.connect()
        rows = conn.execute("SELECT id, name FROM entities ORDER BY id").fetchall()
        entities = [(int(r["id"]), str(r["name"])) for r in rows]

        # Нормализованные имена для быстрого сравнения.
        norm_map: dict[int, str] = {eid: normalize_entity_name(name) for eid, name in entities}

        auto_merge: list[dict[str, Any]] = []
        review: list[dict[str, Any]] = []

        for i in range(len(entities)):
            for j in range(i + 1, len(entities)):
                eid1, name1 = entities[i]
                eid2, name2 = entities[j]
                n1 = norm_map[eid1]
                n2 = norm_map[eid2]

                # Точное совпадение после нормализации.
                if n1 == n2 and n1:
                    score = 1.0
                else:
                    score = self._jaccard(n1, n2)

                if score >= auto_threshold:
                    auto_merge.append(
                        {
                            "entity_id_1": eid1,
                            "entity_id_2": eid2,
                            "name_1": name1,
                            "name_2": name2,
                            "score": round(score, 4),
                        }
                    )
                elif score >= threshold:
                    review.append(
                        {
                            "entity_id_1": eid1,
                            "entity_id_2": eid2,
                            "name_1": name1,
                            "name_2": name2,
                            "score": round(score, 4),
                        }
                    )

        return {"auto_merge": auto_merge, "review": review}

    @staticmethod
    def _jaccard(a: str, b: str) -> float:
        """Jaccard-сходство между двумя строками (по множеству символов/слов)."""
        if not a or not b:
            return 0.0
        set_a = set(a.split())
        set_b = set(b.split())
        if not set_a or not set_b:
            return 0.0
        return len(set_a & set_b) / len(set_a | set_b)

    def merge_entities(self, keep_id: int, drop_id: int) -> None:
        """Сливает drop_id в keep_id: переносит note_entities, добавляет алиас."""
        conn = self.state.db.connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Получаем имя drop-сущности для алиаса.
            row = conn.execute("SELECT name FROM entities WHERE id = ?", (drop_id,)).fetchone()
            drop_name = str(row["name"]) if row else str(drop_id)

            # Переносим все note_entities с drop на keep.
            conn.execute(
                """
                INSERT OR IGNORE INTO note_entities (note_id, entity_id)
                SELECT note_id, ? FROM note_entities WHERE entity_id = ?
                """,
                (keep_id, drop_id),
            )

            # Удаля старые записи note_entities для drop.
            conn.execute("DELETE FROM note_entities WHERE entity_id = ?", (drop_id,))

            # Добавляем алиас drop_name -> keep_id.
            alias_norm = normalize_entity_name(drop_name)
            if alias_norm:
                conn.execute(
                    "INSERT OR IGNORE INTO entity_aliases (alias_norm, canonical_entity_id) VALUES (?, ?)",
                    (alias_norm, keep_id),
                )

            # Удаляем drop-сущность.
            conn.execute("DELETE FROM entities WHERE id = ?", (drop_id,))

            conn.commit()
        except Exception:
            conn.rollback()
            raise
