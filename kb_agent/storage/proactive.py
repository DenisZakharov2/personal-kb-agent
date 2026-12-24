"""Репозиторий проактивных авто-инсайтов, настроек и контекстов проектов (v0.7.0).

Хранит:
- ``proactive_settings`` (singleton id=1) — пресет, каналы доставки, триггеры, пороги;
- ``project_contexts`` — активные проекты, выбранный путь (``chosen_approach_json``),
  известные риски (``known_risks_json``), открытые вопросы, ограничения и эмбеддинг;
- ``proactive_insights`` — очередь инсайтов с дедупликацией по ``evidence_fingerprint``;
- ``proactive_trigger_state`` — курсоры триггеров, cooldown и адаптивная калибровка.

Многошаговые операции записи выполняются атомарно в ``BEGIN IMMEDIATE`` + ``SAVEPOINT``.
Приватные заметки (``is_private = 1``) исключаются по умолчанию (``include_private=False``).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from kb_agent.storage.db import Database
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.slug import slugify

logger = setup_logger("kb_agent.storage.proactive")

VALID_PRESETS: tuple[str, ...] = ("off", "quiet", "balanced", "research", "custom")
VALID_CHANNELS: tuple[str, ...] = ("mcp_session_start", "digest", "webui", "manual_only")
VALID_TRIGGERS: tuple[str, ...] = (
    "cluster_convergence",
    "decision_contradiction",
    "blind_spot_risk",
    "cross_domain_bridge",
    "gap_closure",
)
VALID_INSIGHT_STATUSES: tuple[str, ...] = (
    "unread",
    "shown",
    "useful",
    "already_known",
    "irrelevant",
    "snoozed",
)
VALID_ACK_STATUSES: tuple[str, ...] = ("useful", "already_known", "irrelevant", "snoozed")
VALID_PROJECT_STATUSES: tuple[str, ...] = ("active", "paused", "archived")

DEFAULT_CHANNELS: list[str] = ["mcp_session_start", "digest", "webui"]

PRESET_CONFIGS: dict[str, dict[str, Any]] = {
    "off": {
        "enabled": 0,
        "default_threshold": 0.68,
        "max_per_project_week": 0,
        "max_per_day": 0,
        "cooldown_days": 5,
        "enabled_triggers": [],
    },
    "quiet": {
        "enabled": 1,
        "default_threshold": 0.82,
        "max_per_project_week": 1,
        "max_per_day": 1,
        "cooldown_days": 10,
        "enabled_triggers": [
            "decision_contradiction",
            "blind_spot_risk",
            "cluster_convergence",
        ],
    },
    "balanced": {
        "enabled": 1,
        "default_threshold": 0.68,
        "max_per_project_week": 2,
        "max_per_day": 3,
        "cooldown_days": 5,
        "enabled_triggers": list(VALID_TRIGGERS),
    },
    "research": {
        "enabled": 1,
        "default_threshold": 0.58,
        "max_per_project_week": 4,
        "max_per_day": 5,
        "cooldown_days": 2,
        "enabled_triggers": list(VALID_TRIGGERS),
    },
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except (ValueError, TypeError):
        pass
    return []


def _clean_str_list(items: list[str] | None) -> list[str]:
    if not items:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        cleaned = str(item).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def build_project_embedding_text(project: dict[str, Any]) -> str:
    """Формирует канонический текст проекта для векторизации."""
    parts = [
        f"{project.get('title') or ''}.",
        f"Цель: {project.get('goal') or ''}.",
    ]
    approach = _parse_json_list(
        project.get("chosen_approach") or project.get("chosen_approach_json")
    )
    risks = _parse_json_list(project.get("known_risks") or project.get("known_risks_json"))
    questions = _parse_json_list(
        project.get("open_questions") or project.get("open_questions_json")
    )
    constraints = _parse_json_list(project.get("constraints") or project.get("constraints_json"))
    entities = _parse_json_list(project.get("key_entities") or project.get("key_entities_json"))
    if approach:
        parts.append(f"Выбранный путь: {'; '.join(approach)}.")
    if risks:
        parts.append(f"Известные риски и проблемы: {'; '.join(risks)}.")
    if questions:
        parts.append(f"Вопросы: {'; '.join(questions)}.")
    if constraints:
        parts.append(f"Ограничения: {'; '.join(constraints)}.")
    if entities:
        parts.append(f"Сущности: {', '.join(entities)}.")
    return " ".join(p for p in parts if p.strip())


def effective_cooldown_days(
    project: dict[str, Any],
    settings: dict[str, Any],
    trigger_state: dict[str, Any],
) -> int:
    """Вычисляет эффективный cooldown (удваивается при >= 3 отказах подряд)."""
    proj_cd = project.get("cooldown_days")
    base_cd = int(proj_cd if proj_cd is not None else settings.get("cooldown_days", 5))
    dismissals = int(trigger_state.get("consecutive_dismissals") or 0)
    return base_cd * 2 if dismissals >= 3 else base_cd


class ProactiveRepository:
    """Доменный репозиторий для проактивных инсайтов и контекстов проектов."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def _conn(self) -> sqlite3.Connection:
        return self._db.connect()

    # ---------------------------------------------------------------- settings

    def _row_to_settings(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "enabled": bool(row["enabled"]),
            "preset": str(row["preset"]),
            "delivery_channels": _parse_json_list(row["delivery_channels_json"]),
            "enabled_triggers": _parse_json_list(row["enabled_triggers_json"]),
            "default_threshold": float(row["default_threshold"]),
            "max_per_day": int(row["max_per_day"]),
            "max_per_project_week": int(row["max_per_project_week"]),
            "cooldown_days": int(row["cooldown_days"]),
            "window_days": int(row["window_days"]),
            "onboarding_completed": bool(row["onboarding_completed"]),
            "updated_at": str(row["updated_at"]),
        }

    def get_settings(self) -> dict[str, Any]:
        """Возвращает текущие настройки из singleton-строки proactive_settings(id=1)."""
        conn = self._conn()
        row = conn.execute("SELECT * FROM proactive_settings WHERE id = 1").fetchone()
        if row is None:
            with self._db.transaction() as tx:
                tx.execute("INSERT OR IGNORE INTO proactive_settings (id) VALUES (1)")
            row = conn.execute("SELECT * FROM proactive_settings WHERE id = 1").fetchone()
        assert row is not None
        return self._row_to_settings(row)

    def configure_settings(
        self,
        *,
        preset: str | None = None,
        delivery_channels: list[str] | None = None,
        enabled_triggers: list[str] | None = None,
        default_threshold: float | None = None,
        max_per_day: int | None = None,
        max_per_project_week: int | None = None,
        cooldown_days: int | None = None,
        window_days: int | None = None,
        onboarding_completed: bool | None = None,
    ) -> dict[str, Any]:
        """Обновляет настройки проактивных инсайтов в транзакции BEGIN IMMEDIATE + SAVEPOINT."""
        current = self.get_settings()

        new_preset = preset if preset is not None else current["preset"]
        if new_preset not in VALID_PRESETS:
            raise ValueError(f"Неизвестный пресет: {new_preset}. Допустимы: {VALID_PRESETS}")

        enabled = 1 if current["enabled"] else 0
        threshold = float(current["default_threshold"])
        per_day = int(current["max_per_day"])
        per_week = int(current["max_per_project_week"])
        cooldown = int(current["cooldown_days"])
        window = int(current["window_days"])
        channels = list(current["delivery_channels"])
        triggers = list(current["enabled_triggers"])

        if preset is not None and preset in PRESET_CONFIGS:
            cfg = PRESET_CONFIGS[preset]
            enabled = int(cfg["enabled"])
            threshold = float(cfg["default_threshold"])
            per_day = int(cfg["max_per_day"])
            per_week = int(cfg["max_per_project_week"])
            cooldown = int(cfg["cooldown_days"])
            triggers = list(cfg["enabled_triggers"])
        elif preset == "custom":
            enabled = 1

        has_manual_override = any(
            v is not None
            for v in (
                enabled_triggers,
                default_threshold,
                max_per_day,
                max_per_project_week,
                cooldown_days,
                window_days,
            )
        )

        if delivery_channels is not None:
            cleaned_channels = _clean_str_list(delivery_channels)
            invalid_ch = [c for c in cleaned_channels if c not in VALID_CHANNELS]
            if invalid_ch:
                raise ValueError(f"Недопустимые каналы доставки: {invalid_ch}")
            channels = cleaned_channels

        if enabled_triggers is not None:
            cleaned_triggers = _clean_str_list(enabled_triggers)
            invalid_tr = [t for t in cleaned_triggers if t not in VALID_TRIGGERS]
            if invalid_tr:
                raise ValueError(f"Недопустимые триггеры: {invalid_tr}")
            triggers = cleaned_triggers

        if default_threshold is not None:
            if not (0.40 <= float(default_threshold) <= 0.95):
                raise ValueError("default_threshold должен быть в диапазоне [0.40, 0.95]")
            threshold = float(default_threshold)

        if max_per_day is not None:
            if not (0 <= int(max_per_day) <= 20):
                raise ValueError("max_per_day должен быть в диапазоне [0, 20]")
            per_day = int(max_per_day)

        if max_per_project_week is not None:
            if not (0 <= int(max_per_project_week) <= 20):
                raise ValueError("max_per_project_week должен быть в диапазоне [0, 20]")
            per_week = int(max_per_project_week)

        if cooldown_days is not None:
            if not (1 <= int(cooldown_days) <= 60):
                raise ValueError("cooldown_days должен быть в диапазоне [1, 60]")
            cooldown = int(cooldown_days)

        if window_days is not None:
            if not (3 <= int(window_days) <= 90):
                raise ValueError("window_days должен быть в диапазоне [3, 90]")
            window = int(window_days)

        if has_manual_override and new_preset != "off":
            new_preset = "custom"
            enabled = 1

        onboarded = (
            int(bool(onboarding_completed))
            if onboarding_completed is not None
            else int(bool(current["onboarding_completed"]))
        )
        now = _utc_now_iso()

        with self._db.transaction() as tx, self._db.savepoint("sp_proactive_settings"):
            tx.execute(
                """
                    UPDATE proactive_settings
                    SET enabled = ?,
                        preset = ?,
                        delivery_channels_json = ?,
                        enabled_triggers_json = ?,
                        default_threshold = ?,
                        max_per_day = ?,
                        max_per_project_week = ?,
                        cooldown_days = ?,
                        window_days = ?,
                        onboarding_completed = ?,
                        updated_at = ?
                    WHERE id = 1
                    """,
                (
                    enabled,
                    new_preset,
                    json.dumps(channels, ensure_ascii=False),
                    json.dumps(triggers, ensure_ascii=False),
                    threshold,
                    per_day,
                    per_week,
                    cooldown,
                    window,
                    onboarded,
                    now,
                ),
            )
        return self.get_settings()

    # ---------------------------------------------------------------- projects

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

    # --------------------------------------------------------------- triggers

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

    # --------------------------------------------------------------- insights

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
