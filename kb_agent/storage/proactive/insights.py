"""Очередь инсайтов, курсоры триггеров и калибровка."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from kb_agent.storage.proactive.base import ProactiveRepoBase
from kb_agent.storage.proactive.constants import (
    VALID_ACK_STATUSES,
    _parse_json_list,
    _utc_now_iso,
)
from kb_agent.utils.slug import slugify


class ProactiveInsightsMixin(ProactiveRepoBase):
    """Создание/выборка/показ/ack инсайтов и состояние триггеров."""

    def get_trigger_state(self, project_id: str, trigger_type: str) -> dict[str, Any]:
        row = (
            self._conn()
            .execute(
                """
                SELECT * FROM proactive_trigger_state
                WHERE project_id = ? AND trigger_type = ?
                """,
                (project_id, trigger_type),
            )
            .fetchone()
        )
        if row is None:
            settings = self.get_settings()
            return {
                "project_id": project_id,
                "trigger_type": trigger_type,
                "last_fired_at": None,
                "last_scanned_note_at": None,
                "consecutive_dismissals": 0,
                "effective_min_score": float(settings["default_threshold"]),
            }
        return {
            "project_id": str(row["project_id"]),
            "trigger_type": str(row["trigger_type"]),
            "last_fired_at": row["last_fired_at"],
            "last_scanned_note_at": row["last_scanned_note_at"],
            "consecutive_dismissals": int(row["consecutive_dismissals"]),
            "effective_min_score": float(row["effective_min_score"]),
        }

    def has_fingerprint(self, fingerprint: str) -> bool:
        row = (
            self._conn()
            .execute(
                "SELECT 1 FROM proactive_insights WHERE evidence_fingerprint = ? LIMIT 1",
                (fingerprint,),
            )
            .fetchone()
        )
        return row is not None

    def count_insights_today(
        self,
        *,
        project_id: str | None = None,
        urgent_only: bool = False,
    ) -> int:
        since = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        clauses = ["datetime(created_at) >= datetime(?)"]
        params: list[Any] = [since]
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        if urgent_only:
            clauses.append("severity = 'urgent'")
        sql = f"SELECT COUNT(*) AS cnt FROM proactive_insights WHERE {' AND '.join(clauses)}"
        row = self._conn().execute(sql, params).fetchone()
        return int(row["cnt"]) if row else 0

    def count_insights_project_week(self, project_id: str) -> int:
        since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = (
            self._conn()
            .execute(
                """
                SELECT COUNT(*) AS cnt FROM proactive_insights
                WHERE project_id = ? AND datetime(created_at) >= datetime(?)
                """,
                (project_id, since),
            )
            .fetchone()
        )
        return int(row["cnt"]) if row else 0

    def list_recent_project_embeddings(self, project_id: str, days: int = 60) -> list[bytes]:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = (
            self._conn()
            .execute(
                """
                SELECT embedding_blob FROM proactive_insights
                WHERE project_id = ? AND datetime(created_at) >= datetime(?) AND embedding_blob IS NOT NULL
                """,
                (project_id, since),
            )
            .fetchall()
        )
        return [bytes(r["embedding_blob"]) for r in rows if r["embedding_blob"]]

    def create_insight_and_update_trigger(
        self,
        *,
        project_id: str,
        trigger_type: str,
        severity: str,
        title: str,
        statement: str,
        project_impact: str,
        recommended_action: str,
        evidence_note_ids: list[str],
        evidence_fingerprint: str,
        embedding_blob: bytes | None,
        trigger_score: float,
        novelty_score: float,
        utility_score: float,
        last_scanned_note_at: str | None = None,
    ) -> dict[str, Any]:
        """Атомарно создаёт инсайт и обновляет proactive_trigger_state."""
        insight_id = f"ins_{uuid.uuid4().hex[:12]}"
        now = _utc_now_iso()
        state = self.get_trigger_state(project_id, trigger_type)
        eff_min = float(state["effective_min_score"])

        with self._db.transaction() as tx, self._db.savepoint("sp_create_insight"):
            tx.execute(
                """
                    INSERT INTO proactive_insights (
                        insight_id, project_id, trigger_type, severity,
                        title, statement, project_impact, recommended_action,
                        evidence_note_ids_json, evidence_fingerprint,
                        embedding_blob, trigger_score, novelty_score, utility_score,
                        status, shown_count, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'unread', 0, ?, ?)
                    """,
                (
                    insight_id,
                    project_id,
                    trigger_type,
                    severity,
                    title[:120],
                    statement[:600],
                    project_impact[:500],
                    recommended_action[:300],
                    json.dumps(evidence_note_ids, ensure_ascii=False),
                    evidence_fingerprint,
                    embedding_blob,
                    float(trigger_score),
                    float(novelty_score),
                    float(utility_score),
                    now,
                    now,
                ),
            )
            tx.execute(
                """
                    INSERT INTO proactive_trigger_state (
                        project_id, trigger_type, last_fired_at, last_scanned_note_at,
                        consecutive_dismissals, effective_min_score
                    ) VALUES (?, ?, ?, ?, 0, ?)
                    ON CONFLICT(project_id, trigger_type) DO UPDATE SET
                        last_fired_at = excluded.last_fired_at,
                        last_scanned_note_at = COALESCE(
                            excluded.last_scanned_note_at,
                            proactive_trigger_state.last_scanned_note_at
                        )
                    """,
                (
                    project_id,
                    trigger_type,
                    now,
                    last_scanned_note_at or now,
                    eff_min,
                ),
            )
        result = self.get_insight(insight_id)
        assert result is not None
        return result

    def _enrich_insight_row(
        self,
        row: sqlite3.Row,
        *,
        include_private: bool = False,
        excluded_source_fn: Any | None = None,
    ) -> dict[str, Any] | None:
        """Преобразует строку БД в dict инсайта с двойной проверкой приватности заметок."""
        note_ids = _parse_json_list(row["evidence_note_ids_json"])
        evidence_notes: list[dict[str, Any]] = []
        if note_ids:
            placeholders = ",".join("?" for _ in note_ids)
            note_rows = (
                self._conn()
                .execute(
                    f"""
                    SELECT note_id, title, source_id, is_private, is_archived
                    FROM notes
                    WHERE note_id IN ({placeholders})
                    """,
                    note_ids,
                )
                .fetchall()
            )
            by_id = {str(nr["note_id"]): nr for nr in note_rows}
            for nid in note_ids:
                nr = by_id.get(nid)
                if nr is None:
                    continue
                if not include_private and int(nr["is_private"] or 0) == 1:
                    # Двойная проверка приватности при чтении (п. 8.1 ТЗ):
                    # если хотя бы одна заметка-доказательство стала приватной, скрываем инсайт.
                    return None
                if excluded_source_fn is not None and excluded_source_fn(nr["source_id"]):
                    return None
                evidence_notes.append(
                    {
                        "note_id": str(nr["note_id"]),
                        "title": str(nr["title"] or nr["note_id"]),
                        "source_id": nr["source_id"],
                    }
                )

        return {
            "insight_id": str(row["insight_id"]),
            "project_id": str(row["project_id"]),
            "project_slug": str(row["project_slug"]),
            "project_title": str(row["project_title"]),
            "trigger_type": str(row["trigger_type"]),
            "severity": str(row["severity"]),
            "title": str(row["title"]),
            "statement": str(row["statement"]),
            "project_impact": str(row["project_impact"]),
            "recommended_action": str(row["recommended_action"] or ""),
            "evidence_note_ids": note_ids,
            "evidence_notes": evidence_notes,
            "trigger_score": float(row["trigger_score"]),
            "novelty_score": float(row["novelty_score"]),
            "utility_score": float(row["utility_score"]),
            "status": str(row["status"]),
            "snooze_until": row["snooze_until"],
            "shown_count": int(row["shown_count"]),
            "user_note": row["user_note"],
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def get_insight(
        self,
        insight_id: str,
        *,
        include_private: bool = False,
        excluded_source_fn: Any | None = None,
    ) -> dict[str, Any] | None:
        row = (
            self._conn()
            .execute(
                """
                SELECT pi.*, pc.slug AS project_slug, pc.title AS project_title
                FROM proactive_insights pi
                JOIN project_contexts pc ON pc.project_id = pi.project_id
                WHERE pi.insight_id = ?
                """,
                (insight_id,),
            )
            .fetchone()
        )
        if row is None:
            return None
        return self._enrich_insight_row(
            row, include_private=include_private, excluded_source_fn=excluded_source_fn
        )

    def list_unread_insights(
        self,
        *,
        project_slug: str | None = None,
        limit: int = 5,
        include_private: bool = False,
        excluded_source_fn: Any | None = None,
    ) -> list[dict[str, Any]]:
        """Возвращает непрочитанные (и размороженные после snooze) инсайты."""
        now = _utc_now_iso()
        clauses = [
            "(pi.status = 'unread' OR (pi.status = 'snoozed' AND pi.snooze_until <= ?))",
        ]
        params: list[Any] = [now]
        if project_slug:
            clauses.append("pc.slug = ?")
            params.append(slugify(project_slug) or project_slug.strip().lower())
        sql = f"""
            SELECT pi.*, pc.slug AS project_slug, pc.title AS project_title
            FROM proactive_insights pi
            JOIN project_contexts pc ON pc.project_id = pi.project_id
            WHERE {" AND ".join(clauses)}
            ORDER BY
                CASE pi.severity WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,
                pi.utility_score DESC,
                pi.created_at DESC
            LIMIT ?
        """
        params.append(max(1, int(limit) * 3))
        rows = self._conn().execute(sql, params).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = self._enrich_insight_row(
                row, include_private=include_private, excluded_source_fn=excluded_source_fn
            )
            if item is not None:
                results.append(item)
                if len(results) >= limit:
                    break
        return results

    def list_insights(
        self,
        *,
        status: str | None = None,
        project_slug: str | None = None,
        limit: int = 20,
        include_private: bool = False,
        excluded_source_fn: Any | None = None,
    ) -> list[dict[str, Any]]:
        """Возвращает инсайты с фильтрацией по статусу и проекту."""
        if status == "unread":
            return self.list_unread_insights(
                project_slug=project_slug,
                limit=limit,
                include_private=include_private,
                excluded_source_fn=excluded_source_fn,
            )
        clauses: list[str] = ["1 = 1"]
        params: list[Any] = []
        if status and status != "all":
            clauses.append("pi.status = ?")
            params.append(status)
        if project_slug:
            clauses.append("pc.slug = ?")
            params.append(slugify(project_slug) or project_slug.strip().lower())
        sql = f"""
            SELECT pi.*, pc.slug AS project_slug, pc.title AS project_title
            FROM proactive_insights pi
            JOIN project_contexts pc ON pc.project_id = pi.project_id
            WHERE {" AND ".join(clauses)}
            ORDER BY
                CASE pi.severity WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,
                pi.utility_score DESC,
                pi.created_at DESC
            LIMIT ?
        """
        params.append(max(1, int(limit) * 2))
        rows = self._conn().execute(sql, params).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = self._enrich_insight_row(
                row, include_private=include_private, excluded_source_fn=excluded_source_fn
            )
            if item is not None:
                results.append(item)
                if len(results) >= limit:
                    break
        return results

    def mark_insights_shown(self, insight_ids: list[str]) -> int:
        """Инкрементирует shown_count и переводит в 'shown' после >= 2 показов."""
        if not insight_ids:
            return 0
        now = _utc_now_iso()
        updated = 0
        with self._db.transaction() as tx, self._db.savepoint("sp_mark_shown"):
            for iid in insight_ids:
                cur = tx.execute(
                    """
                        UPDATE proactive_insights
                        SET shown_count = shown_count + 1,
                            status = CASE
                                WHEN status IN ('unread', 'snoozed') AND shown_count + 1 >= 2
                                THEN 'shown'
                                WHEN status = 'snoozed'
                                THEN 'unread'
                                ELSE status
                            END,
                            updated_at = ?
                        WHERE insight_id = ?
                        """,
                    (now, iid),
                )
                updated += cur.rowcount
        return updated

    def ack_insight(
        self,
        *,
        insight_id: str,
        status: str,
        snooze_days: int = 7,
        user_note: str | None = None,
        include_private: bool = False,
    ) -> dict[str, Any]:
        """Фиксирует реакцию пользователя и пересчитывает адаптивную калибровку."""
        if status not in VALID_ACK_STATUSES:
            raise ValueError(
                f"Недопустимый статус реакции: {status}. Ожидается: {VALID_ACK_STATUSES}"
            )
        row = (
            self._conn()
            .execute(
                "SELECT project_id, trigger_type FROM proactive_insights WHERE insight_id = ?",
                (insight_id,),
            )
            .fetchone()
        )
        if row is None:
            raise KeyError(f"Инсайт не найден: {insight_id}")

        project_id = str(row["project_id"])
        trigger_type = str(row["trigger_type"])
        now_dt = datetime.now(timezone.utc)
        now = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        snooze_until = (
            (now_dt + timedelta(days=max(1, int(snooze_days)))).strftime("%Y-%m-%dT%H:%M:%SZ")
            if status == "snoozed"
            else None
        )

        trigger_state = self.get_trigger_state(project_id, trigger_type)
        cur_score = float(trigger_state["effective_min_score"])
        cur_dismissals = int(trigger_state["consecutive_dismissals"])

        if status == "useful":
            new_score = max(0.55, round(cur_score - 0.03, 4))
            new_dismissals = 0
        elif status == "already_known":
            new_score = min(0.92, round(cur_score + 0.04, 4))
            new_dismissals = cur_dismissals + 1
        elif status == "irrelevant":
            new_score = min(0.95, round(cur_score + 0.07, 4))
            new_dismissals = cur_dismissals + 1
        else:
            # snoozed — калибровка не меняется
            new_score = cur_score
            new_dismissals = cur_dismissals

        with self._db.transaction() as tx, self._db.savepoint("sp_ack_insight"):
            tx.execute(
                """
                    UPDATE proactive_insights
                    SET status = ?,
                        snooze_until = ?,
                        user_note = COALESCE(?, user_note),
                        updated_at = ?
                    WHERE insight_id = ?
                    """,
                (status, snooze_until, user_note, now, insight_id),
            )
            tx.execute(
                """
                    INSERT INTO proactive_trigger_state (
                        project_id, trigger_type, last_fired_at, last_scanned_note_at,
                        consecutive_dismissals, effective_min_score
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(project_id, trigger_type) DO UPDATE SET
                        consecutive_dismissals = excluded.consecutive_dismissals,
                        effective_min_score = excluded.effective_min_score
                    """,
                (
                    project_id,
                    trigger_type,
                    trigger_state.get("last_fired_at"),
                    trigger_state.get("last_scanned_note_at"),
                    new_dismissals,
                    new_score,
                ),
            )

        updated_insight = self.get_insight(insight_id, include_private=include_private)
        if updated_insight is None:
            return {
                "insight": {"insight_id": insight_id, "status": status},
                "trigger_state": self.get_trigger_state(project_id, trigger_type),
                "needs_context_review": False,
            }
        needs_context_review = status == "irrelevant" and new_dismissals >= 3
        return {
            "insight": updated_insight,
            "trigger_state": self.get_trigger_state(project_id, trigger_type),
            "needs_context_review": needs_context_review,
        }
