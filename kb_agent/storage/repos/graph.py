"""GraphRepository — таблицы ``entities``, ``note_entities``, ``note_links`` (Трек B1).

Методы: save_note_facts, get_note_facts, get_notes_by_entity, list_entities,
get_note_links, add_link.
"""

from __future__ import annotations

import json
from typing import Any

from kb_agent.storage.db import Database


class GraphRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ---------------------------------------------------------------- save facts
    def save_note_facts(
        self,
        note_id: str,
        entities: list[str] | list[dict] | None = None,
        key_claims: list[str] | None = None,
        confidence: float | None = None,
    ) -> None:
        """Сохраняет entities/key_claims/confidence заметки (идемпотентно)."""
        conn = self.db.connect()
        normalized: list[tuple[str, str | None]] = []
        seen: set[str] = set()
        for item in entities or []:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                etype = item.get("type")
                etype = str(etype).strip() if etype else "concept"
            else:
                name = str(item).strip()
                etype = "concept"
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            normalized.append((name, etype))
        claims = [str(c).strip() for c in (key_claims or []) if str(c).strip()]
        clamped = None
        if confidence is not None:
            try:
                clamped = max(0.0, min(1.0, float(confidence)))
            except (TypeError, ValueError):
                clamped = None
        conn.execute(
            "UPDATE notes SET key_claims = ?, confidence = ? WHERE note_id = ?",
            (json.dumps(claims, ensure_ascii=False), clamped, note_id),
        )
        conn.execute("DELETE FROM note_entities WHERE note_id = ?", (note_id,))
        for name, etype in normalized:
            conn.execute(
                """
                INSERT INTO entities (name, type, canonical_name) VALUES (?, ?, ?)
                ON CONFLICT(name, type) DO NOTHING
                """,
                (name, etype, name),
            )
            row = conn.execute(
                "SELECT id FROM entities WHERE name = ? AND type IS ?",
                (name, etype),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO note_entities (note_id, entity_id) VALUES (?, ?)",
                    (note_id, row["id"]),
                )
        conn.commit()

    # ---------------------------------------------------------------- get facts
    def get_note_facts(self, note_id: str) -> dict[str, Any]:
        """Возвращает {entities: [{name,type}], key_claims: [...], confidence}."""
        conn = self.db.connect()
        row = conn.execute(
            "SELECT key_claims, confidence FROM notes WHERE note_id = ?", (note_id,)
        ).fetchone()
        claims: list[str] = []
        confidence: float | None = None
        if row is not None:
            try:
                parsed = json.loads(row["key_claims"] or "[]")
                if isinstance(parsed, list):
                    claims = [str(c) for c in parsed]
            except (ValueError, TypeError):
                claims = []
            if row["confidence"] is not None:
                confidence = float(row["confidence"])
        entity_rows = conn.execute(
            """
            SELECT e.name, e.type FROM note_entities ne
            JOIN entities e ON e.id = ne.entity_id
            WHERE ne.note_id = ? ORDER BY e.name ASC
            """,
            (note_id,),
        ).fetchall()
        return {
            "entities": [{"name": r["name"], "type": r["type"]} for r in entity_rows],
            "key_claims": claims,
            "confidence": confidence,
        }

    # ----------------------------------------------------------- by entity
    def get_notes_by_entity(
        self,
        name: str,
        limit: int = 20,
        *,
        include_private: bool = False,
    ) -> list[dict[str, Any]]:
        """Заметки, связанные с сущностью по имени (без учёта регистра)."""
        conn = self.db.connect()
        priv_clause = "" if include_private else "AND COALESCE(n.is_private, 0) = 0"
        rows = conn.execute(
            f"""
            SELECT n.note_id, n.title, n.topic, n.tags, n.created_at
            FROM note_entities ne
            JOIN entities e ON e.id = ne.entity_id
            JOIN notes n ON n.note_id = ne.note_id
            WHERE LOWER(e.name) = LOWER(?)
              AND COALESCE(n.is_archived, 0) = 0
              {priv_clause}
            ORDER BY n.created_at DESC, n.note_id ASC
            LIMIT ?
            """,
            (name.strip(), limit),
        ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------ list
    def list_entities(self, limit: int = 200) -> list[dict[str, Any]]:
        """Список сущностей с числом связанных заметок (частые — первыми)."""
        conn = self.db.connect()
        rows = conn.execute(
            """
            SELECT e.name, e.type, COUNT(ne.note_id) AS note_count
            FROM entities e
            LEFT JOIN note_entities ne ON ne.entity_id = e.id
            GROUP BY e.id
            ORDER BY note_count DESC, e.name ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    # ---------------------------------------------------------- links
    def get_note_links(self, note_id: str) -> list[dict[str, Any]]:
        """Все связи заметки из note_links (исходящие и входящие)."""
        conn = self.db.connect()
        rows = conn.execute(
            """
            SELECT source_note_id, target_note_id, link_type FROM note_links
            WHERE source_note_id = ? OR target_note_id = ?
            ORDER BY link_type, source_note_id, target_note_id
            """,
            (note_id, note_id),
        ).fetchall()
        return [dict(row) for row in rows]

    # -------------------------------------------------------------- add link
    def add_link(self, source_note_id: str, target_note_id: str, link_type: str) -> None:
        conn = self.db.connect()
        conn.execute(
            """
            INSERT OR IGNORE INTO note_links (source_note_id, target_note_id, link_type)
            VALUES (?, ?, ?)
            """,
            (source_note_id, target_note_id, link_type),
        )
        conn.commit()

    def add_note_entity(self, note_id: str, entity_id: int) -> None:
        """Привязывает заметку к сущности (note_entities)."""
        conn = self.db.connect()
        conn.execute(
            """
            INSERT OR IGNORE INTO note_entities (note_id, entity_id)
            VALUES (?, ?)
            """,
            (note_id, entity_id),
        )
        conn.commit()
