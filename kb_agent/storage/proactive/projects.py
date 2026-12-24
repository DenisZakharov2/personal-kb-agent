"""Контексты проектов (``project_contexts``)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from kb_agent.storage.proactive.base import ProactiveRepoBase
from kb_agent.storage.proactive.constants import (
    VALID_PROJECT_STATUSES,
    _clean_str_list,
    _parse_json_list,
    _utc_now_iso,
)
from kb_agent.utils.slug import slugify


class ProactiveProjectsMixin(ProactiveRepoBase):
    """CRUD проектов, выбранного пути, рисков и эмбеддинга контекста."""

    def _row_to_project(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "project_id": str(row["project_id"]),
            "slug": str(row["slug"]),
            "title": str(row["title"]),
            "goal": str(row["goal"]),
            "chosen_approach": _parse_json_list(row["chosen_approach_json"]),
            "known_risks": _parse_json_list(row["known_risks_json"]),
            "open_questions": _parse_json_list(row["open_questions_json"]),
            "constraints": _parse_json_list(row["constraints_json"]),
            "key_entities": _parse_json_list(row["key_entities_json"]),
            "related_topics": _parse_json_list(row["related_topics_json"]),
            "embedding_blob": row["embedding_blob"],
            "status": str(row["status"]),
            "priority": int(row["priority"]),
            "sensitivity_threshold": (
                float(row["sensitivity_threshold"])
                if row["sensitivity_threshold"] is not None
                else None
            ),
            "cooldown_days": (
                int(row["cooldown_days"]) if row["cooldown_days"] is not None else None
            ),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def upsert_project(
        self,
        *,
        slug: str,
        title: str,
        goal: str,
        chosen_approach: list[str] | None = None,
        known_risks: list[str] | None = None,
        open_questions: list[str] | None = None,
        constraints: list[str] | None = None,
        key_entities: list[str] | None = None,
        related_topics: list[str] | None = None,
        priority: int = 2,
        sensitivity_threshold: float | None = None,
        cooldown_days: int | None = None,
        status: str = "active",
        embedding_blob: bytes | None = None,
    ) -> dict[str, Any]:
        """Создаёт или обновляет контекст проекта по slug (BEGIN IMMEDIATE + SAVEPOINT).

        ``None`` в списковых полях означает «не трогать текущее значение» при обновлении;
        ``[]`` — явная очистка поля. Если любое из текстовых полей проекта меняется,
        ``embedding_blob`` сбрасывается в ``None`` (пересчитается лениво).
        """
        clean_slug = slugify(slug) or slug.strip().lower()
        if not clean_slug:
            raise ValueError("Поле slug не может быть пустым")
        if status not in VALID_PROJECT_STATUSES:
            raise ValueError(f"Недопустимый статус проекта: {status}")
        if not (1 <= int(priority) <= 3):
            raise ValueError("priority должен быть в диапазоне [1, 3]")
        if sensitivity_threshold is not None and not (0.40 <= float(sensitivity_threshold) <= 0.95):
            raise ValueError("sensitivity_threshold должен быть в диапазоне [0.40, 0.95]")
        if cooldown_days is not None and not (1 <= int(cooldown_days) <= 60):
            raise ValueError("cooldown_days должен быть в диапазоне [1, 60]")

        now = _utc_now_iso()
        existing = self.get_project_by_slug(clean_slug)
        project_id = existing["project_id"] if existing else f"prj_{uuid.uuid4().hex[:12]}"

        # none_vs_empty: None = не трогать, [] = очистить, иначе — новое значение.
        def _resolve(new_val: list[str] | None, existing_val: list[str]) -> list[str]:
            if new_val is None:
                return existing_val
            return _clean_str_list(new_val)

        approach_val = _resolve(
            chosen_approach, existing.get("chosen_approach", []) if existing else []
        )
        risks_val = _resolve(known_risks, existing.get("known_risks", []) if existing else [])
        questions_val = _resolve(
            open_questions, existing.get("open_questions", []) if existing else []
        )
        constraints_val = _resolve(constraints, existing.get("constraints", []) if existing else [])
        entities_val = _resolve(key_entities, existing.get("key_entities", []) if existing else [])
        topics_val = _resolve(
            related_topics, existing.get("related_topics", []) if existing else []
        )

        # Если хоть одно текстовое поле передано явно (не None) — сбрасываем эмбеддинг,
        # чтобы _ensure_project_embedding пересчитал вектор при следующем сканировании.
        # title и goal входят в текст проекта для вектора, поэтому их изменение тоже
        # сбрасывает embedding_blob.
        text_fields_changed = existing is not None and (
            title is not None
            or goal is not None
            or chosen_approach is not None
            or known_risks is not None
            or open_questions is not None
            or constraints is not None
            or key_entities is not None
            or related_topics is not None
        )

        with self._db.transaction() as tx, self._db.savepoint("sp_upsert_project"):
            if existing:
                # Явный embedding_blob сохраняется; при изменении текстовых полей
                # без нового блоба — сбрасываем в None (пересчитается лениво).
                if embedding_blob is not None:
                    blob = embedding_blob
                elif text_fields_changed:
                    blob = None
                else:
                    blob = existing.get("embedding_blob")
                tx.execute(
                    """
                        UPDATE project_contexts
                        SET title = ?,
                            goal = ?,
                            chosen_approach_json = ?,
                            known_risks_json = ?,
                            open_questions_json = ?,
                            constraints_json = ?,
                            key_entities_json = ?,
                            related_topics_json = ?,
                            embedding_blob = ?,
                            status = ?,
                            priority = ?,
                            sensitivity_threshold = ?,
                            cooldown_days = ?,
                            updated_at = ?
                        WHERE project_id = ?
                        """,
                    (
                        title.strip(),
                        goal.strip(),
                        json.dumps(approach_val, ensure_ascii=False),
                        json.dumps(risks_val, ensure_ascii=False),
                        json.dumps(questions_val, ensure_ascii=False),
                        json.dumps(constraints_val, ensure_ascii=False),
                        json.dumps(entities_val, ensure_ascii=False),
                        json.dumps(topics_val, ensure_ascii=False),
                        blob,
                        status,
                        int(priority),
                        sensitivity_threshold,
                        cooldown_days,
                        now,
                        project_id,
                    ),
                )
            else:
                tx.execute(
                    """
                        INSERT INTO project_contexts (
                            project_id, slug, title, goal,
                            chosen_approach_json, known_risks_json,
                            open_questions_json, constraints_json,
                            key_entities_json, related_topics_json,
                            embedding_blob, status, priority,
                            sensitivity_threshold, cooldown_days,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                    (
                        project_id,
                        clean_slug,
                        title.strip(),
                        goal.strip(),
                        json.dumps(approach_val, ensure_ascii=False),
                        json.dumps(risks_val, ensure_ascii=False),
                        json.dumps(questions_val, ensure_ascii=False),
                        json.dumps(constraints_val, ensure_ascii=False),
                        json.dumps(entities_val, ensure_ascii=False),
                        json.dumps(topics_val, ensure_ascii=False),
                        embedding_blob,
                        status,
                        int(priority),
                        sensitivity_threshold,
                        cooldown_days,
                        now,
                        now,
                    ),
                )
        result = self.get_project_by_slug(clean_slug)
        assert result is not None
        return result

    def get_project_by_slug(self, slug: str) -> dict[str, Any] | None:
        clean_slug = slugify(slug) or slug.strip().lower()
        row = (
            self._conn()
            .execute("SELECT * FROM project_contexts WHERE slug = ?", (clean_slug,))
            .fetchone()
        )
        return self._row_to_project(row) if row else None

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        row = (
            self._conn()
            .execute("SELECT * FROM project_contexts WHERE project_id = ?", (project_id,))
            .fetchone()
        )
        return self._row_to_project(row) if row else None

    def list_projects(self, *, status: str | None = None) -> list[dict[str, Any]]:
        conn = self._conn()
        if status is not None:
            rows = conn.execute(
                """
                SELECT * FROM project_contexts
                WHERE status = ?
                ORDER BY priority ASC, updated_at DESC
                """,
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM project_contexts ORDER BY priority ASC, updated_at DESC"
            ).fetchall()
        return [self._row_to_project(r) for r in rows]

    def set_project_status(self, slug: str, status: str) -> bool:
        if status not in VALID_PROJECT_STATUSES:
            raise ValueError(f"Недопустимый статус проекта: {status}")
        clean_slug = slugify(slug) or slug.strip().lower()
        now = _utc_now_iso()
        with self._db.transaction() as tx, self._db.savepoint("sp_project_status"):
            cur = tx.execute(
                "UPDATE project_contexts SET status = ?, updated_at = ? WHERE slug = ?",
                (status, now, clean_slug),
            )
        return cur.rowcount > 0

    def seed_projects_from_goals(self, goals: list[str]) -> int:
        """Мягкий seed-импорт активных целей в project_contexts, если таблица пуста."""
        if not goals:
            return 0
        count_row = self._conn().execute("SELECT COUNT(*) AS cnt FROM project_contexts").fetchone()
        if count_row and int(count_row["cnt"]) > 0:
            return 0
        created = 0
        for idx, goal_text in enumerate(goals, start=1):
            text = str(goal_text).strip()
            if not text:
                continue
            slug = slugify(text[:48]) or f"goal-{idx}"
            if self.get_project_by_slug(slug) is not None:
                slug = f"{slug}-{idx}"
            self.upsert_project(
                slug=slug,
                title=text[:80],
                goal=text,
                priority=2,
            )
            created += 1
        return created
