"""Нативные MCP Resources и Resource Templates (Трек C1).

Реализует:
- ``list_resources()`` — 4 статических ресурса (profile, moc, digests/latest, metrics)
- ``list_resource_templates()`` — 3 шаблона (notes/{note_id}, topics/{topic}, sessions/{session_id})
- ``read_resource(uri)`` — чтение ресурса с проверкой приватности

Все тексты заметок оборачиваются в ``<untrusted_note>`` (инвариант 4 AGENTS.md).
Приватные заметки исключаются по умолчанию (include_private=False).
Регистрируются через ``register_resources_handlers(app)`` из ``kb_agent.agents.mcp.server``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from uuid import UUID

from mcp.types import Resource, ResourceTemplate

from kb_agent.agents.mcp.helpers import _wrap_untrusted_note
from kb_agent.agents.mcp.runtime import _runtime
from kb_agent.config import AppConfig
from kb_agent.core.metrics import get_metrics
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.mcp.resources")


# ---------------------------------------------------------------------------
# URI константы
# ---------------------------------------------------------------------------

PROFILE_URI = "kb://profile"
MOC_URI = "kb://moc"
DIGESTS_LATEST_URI = "kb://digests/latest"
METRICS_URI = "kb://metrics"
INSIGHTS_UNREAD_URI = "kb://insights/unread"

STATIC_RESOURCES: list[Resource] = [
    Resource(
        uri=PROFILE_URI,  # type: ignore[arg-type]
        name="Профиль пользователя",
        description="Актуальные темы, интересы и цели пользователя (без секретов)",
        mimeType="application/json",
    ),
    Resource(
        uri=MOC_URI,  # type: ignore[arg-type]
        name="Карта содержания базы знаний",
        description="MOC — обзор тем и заметок в базе знаний",
        mimeType="text/markdown",
    ),
    Resource(
        uri=DIGESTS_LATEST_URI,  # type: ignore[arg-type]
        name="Последний дайджест",
        description="Последний сгенерированный дайджест заметок",
        mimeType="text/markdown",
    ),
    Resource(
        uri=METRICS_URI,  # type: ignore[arg-type]
        name="Метрики здоровья KB",
        description="Снимок статистики и здоровья базы знаний",
        mimeType="application/json",
    ),
    Resource(
        uri=INSIGHTS_UNREAD_URI,  # type: ignore[arg-type]
        name="Непрочитанные проактивные инсайты",
        description="Очередь непрочитанных проактивных авто-инсайтов по проектам (v0.7.0)",
        mimeType="application/json",
    ),
]

RESOURCE_TEMPLATES: list[ResourceTemplate] = [
    ResourceTemplate(
        uriTemplate="kb://notes/{note_id}",
        name="Заметка",
        description="Чтение конкретной заметки как ресурса",
        mimeType="text/markdown",
    ),
    ResourceTemplate(
        uriTemplate="kb://topics/{topic}",
        name="Тема",
        description="Сводка и список заметок по теме",
        mimeType="application/json",
    ),
    ResourceTemplate(
        uriTemplate="kb://sessions/{session_id}",
        name="Сессия",
        description="Саммари и факты конкретной сессии агента",
        mimeType="application/json",
    ),
    ResourceTemplate(
        uriTemplate="kb://projects/{slug}/insights",
        name="Инсайты проекта",
        description="Активные и исторические проактивные инсайты по проекту",
        mimeType="application/json",
    ),
]


# ---------------------------------------------------------------------------
# Вспомогательные
# ---------------------------------------------------------------------------


def _get_env() -> tuple[AppConfig, StateManager, Any]:
    _config, state, _llm = _runtime.get()
    return _config, state, _llm


def _is_valid_uuid(value: str) -> bool:
    try:
        UUID(str(value))
        return True
    except (ValueError, AttributeError):
        return False


def _read_profile(config: AppConfig) -> dict[str, Any]:
    """Читает user_profile.yaml и возвращает только безопасные поля."""
    try:
        import yaml

        profile_path = config.profile_file
        if not profile_path.exists():
            return {}
        data = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
        user = data.get("user", data) if isinstance(data, dict) else {}
        # Только безопасные поля — без токенов, путей, секретов.
        safe: dict[str, Any] = {}
        for key in ("topics", "goals", "goal", "tasks", "interests", "language"):
            if key in user:
                safe[key] = user[key]
        return safe
    except Exception:  # pragma: no cover - защита от битого профиля
        logger.exception("Не удалось прочитать профиль пользователя")
        return {}


# ---------------------------------------------------------------------------
# MCP Resource хендлеры
# ---------------------------------------------------------------------------


async def list_resources() -> list[Resource]:
    """Возвращает список статических ресурсов."""
    return STATIC_RESOURCES


async def list_resource_templates() -> list[ResourceTemplate]:
    """Возвращает список шаблонов ресурсов."""
    return RESOURCE_TEMPLATES


async def read_resource(uri: Any) -> str:
    """Читает ресурс по URI через выделенный однопоточный executor SQLite."""
    uri_str = str(uri)
    return await asyncio.get_running_loop().run_in_executor(
        _runtime.get_executor(), _read_resource_sync, uri_str
    )


def _read_resource_sync(uri_str: str) -> str:
    """Синхронная часть чтения ресурса (выполняется в executor-потоке)."""
    parsed = urlparse(uri_str)
    if parsed.scheme != "kb":
        raise ValueError(f"Неподдерживаемая схема URI: {uri_str}")

    path = f"/{parsed.netloc}{parsed.path}" if parsed.netloc else parsed.path
    config, state, llm = _get_env()

    if path == "/profile":
        data = _read_profile(config)
        return json.dumps(data, ensure_ascii=False, indent=2)

    if path == "/moc":
        # Всегда формируем Markdown в памяти с include_private=False — без
        # чтения непроверенного vault/MOC.md с диска, без записи на диск и
        # без LLM-вызова.
        notes = state.list_notes_by_period(
            include_archived=False, include_private=False, limit=1000
        )
        excluded_fn = llm.is_source_excluded if hasattr(llm, "is_source_excluded") else None
        lines: list[str] = ["# Карта контента (MOC)", ""]
        for n in notes:
            sid = n.get("source_id")
            if excluded_fn is not None and excluded_fn(sid):
                continue
            title = (
                str(n.get("title") or n.get("note_id") or "Без названия")
                .replace("[", "(")
                .replace("]", ")")
                .replace("|", "/")
            )
            topic = str(n.get("topic") or "Общее").replace("[", "(").replace("]", ")")
            lines.append(f"- [[{n.get('note_id')}|{title}]] ({topic})")
        if len(notes) >= 1000:
            lines.append("")
            lines.append("_Примечание: список ограничен первыми 1000 заметками._")
        return "\n".join(lines)

    if path == "/digests/latest":
        digests = state.list_digests(limit=1)
        if not digests:
            return "Дайджестов пока нет."
        digest = digests[0]
        file_path = digest.get("file_path")
        if file_path:
            from pathlib import Path as _Path

            p = _Path(file_path)
            vault_root = (
                Path(config.vault_dir).resolve()
                if config.vault_dir
                else Path(config.data_dir).resolve() / "vault"
            )
            resolved_p = p.resolve()
            if resolved_p.is_relative_to(vault_root.resolve()) and resolved_p.exists():
                return _wrap_untrusted_note(
                    p.read_text(encoding="utf-8"), digest.get("digest_id", "latest"), "Дайджест"
                )
        return _wrap_untrusted_note(
            digest.get("content", "") or "(дайджест без содержимого)",
            digest.get("digest_id", "latest"),
            "Дайджест",
        )

    if path == "/metrics":
        metrics = get_metrics(state)
        return json.dumps(metrics, ensure_ascii=False, indent=2, default=str)

    # --- Resource Templates ---

    if path.startswith("/notes/"):
        note_id = unquote(path[len("/notes/") :])
        if not note_id:
            raise ValueError("note_id не указан в URI")
        note = state.get_note(note_id)
        if note is None:
            raise ValueError(f"Заметка не найдена: {note_id}")
        if note.get("is_private"):
            raise ValueError(f"Заметка {note_id} приватная и недоступна через ресурс")
        excluded_fn = llm.is_source_excluded if hasattr(llm, "is_source_excluded") else None
        if excluded_fn is not None and excluded_fn(note.get("source_id")):
            raise ValueError(f"Заметка {note_id} относится к исключённому источнику (KB_REDACT_SOURCES)")
        content = note.get("content") or note.get("raw_content") or ""
        title = note.get("title") or note_id
        return _wrap_untrusted_note(content, note_id, title)

    if path.startswith("/topics/"):
        topic = unquote(path[len("/topics/") :])
        if not topic:
            raise ValueError("topic не указан в URI")
        notes = state.list_notes_by_topic(topic, limit=50, include_private=False)
        topics_result: list[dict[str, Any]] = [
            {
                "note_id": n.get("note_id"),
                "title": n.get("title"),
                "topic": n.get("topic"),
                "tags": n.get("tags"),
                "created_at": n.get("created_at"),
            }
            for n in notes
        ]
        return json.dumps({"topic": topic, "notes": topics_result}, ensure_ascii=False, indent=2)

    if path.startswith("/sessions/"):
        session_id = unquote(path[len("/sessions/") :])
        if not session_id:
            raise ValueError("session_id не указан в URI")
        session_raw = state.get_session(session_id)
        session: dict[str, Any] | None = session_raw if isinstance(session_raw, dict) else None
        memories = state.list_memories(session_id=session_id, limit=100, namespace="default")
        wrapped_memories = [
            {
                **m,
                "content": _wrap_untrusted_note(
                    str(m.get("content") or ""),
                    str(m.get("memory_id") or session_id),
                    "Память сессии",
                ),
            }
            for m in memories
        ]
        wrapped_session = (
            {
                **session,
                "summary": _wrap_untrusted_note(
                    str(session.get("summary") or ""), session_id, "Сводка сессии"
                ),
            }
            if session and session.get("summary")
            else session
        )
        session_result: Any = {
            "session": wrapped_session,
            "memories": wrapped_memories,
        }
        return json.dumps(session_result, ensure_ascii=False, indent=2, default=str)

    if path == "/insights/unread":
        from datetime import datetime, timezone

        settings = state.proactive.get_settings()
        global_on = getattr(config, "proactive_insights_enabled", True)
        if not global_on or not settings["enabled"] or settings["preset"] == "off":
            off_payload = {
                "enabled": False,
                "preset": "off" if not global_on else settings["preset"],
                "onboarding_completed": settings["onboarding_completed"],
                "delivery_channels": settings["delivery_channels"],
                "unread_count": 0,
                "insights": [],
            }
            return json.dumps(off_payload, ensure_ascii=False, indent=2)

        excluded_fn = llm.is_source_excluded if hasattr(llm, "is_source_excluded") else None
        raw_items = state.proactive.list_unread_insights(
            limit=5,
            include_private=False,
            excluded_source_fn=excluded_fn,
        )
        wrapped_items = [
            {
                "insight_id": it["insight_id"],
                "project_slug": it["project_slug"],
                "project_title": it["project_title"],
                "trigger_type": it["trigger_type"],
                "severity": it["severity"],
                "utility_score": it["utility_score"],
                "title": _wrap_untrusted_note(str(it["title"]), f"{it['insight_id']}:title", it["title"]),
                "statement": _wrap_untrusted_note(it["statement"], it["insight_id"], it["title"]),
                "project_impact": _wrap_untrusted_note(
                    str(it.get("project_impact") or ""), f"{it['insight_id']}:impact", it["title"]
                ),
                "recommended_action": _wrap_untrusted_note(
                    str(it.get("recommended_action") or ""), f"{it['insight_id']}:action", it["title"]
                ),
                "evidence_notes": [
                    _wrap_untrusted_note(str(ev), f"{it['insight_id']}:evidence", it["title"])
                    for ev in (it.get("evidence_notes") or [])
                ],
                "created_at": it["created_at"],
            }
            for it in raw_items
        ]
        payload = {
            "enabled": True,
            "preset": settings["preset"],
            "onboarding_completed": settings["onboarding_completed"],
            "delivery_channels": settings["delivery_channels"],
            "unread_count": len(wrapped_items),
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "insights": wrapped_items,
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    if path.startswith("/projects/") and path.endswith("/insights"):
        slug = unquote(path[len("/projects/") : -len("/insights")].strip("/"))
        if not slug:
            raise ValueError("slug проекта не указан в URI")
        project = state.proactive.get_project_by_slug(slug)
        if project is None:
            raise ValueError(f"Проект не найден: {slug}")
        excluded_fn = llm.is_source_excluded if hasattr(llm, "is_source_excluded") else None
        items = state.proactive.list_insights(
            status="all",
            project_slug=slug,
            limit=10,
            include_private=False,
            excluded_source_fn=excluded_fn,
        )
        safe_proj = {k: v for k, v in project.items() if k != "embedding_blob"}
        for it in items:
            it["statement"] = _wrap_untrusted_note(it["statement"], it["insight_id"], it["title"])
        return json.dumps(
            {"project": safe_proj, "insights": items},
            ensure_ascii=False,
            indent=2,
            default=str,
        )

    raise ValueError(f"Неизвестный ресурс: {uri_str}")


def register_resources_handlers(app: Any) -> None:
    """Регистрирует хендлеры ресурсов на MCP-сервере."""

    @app.list_resources()
    async def _list_resources() -> list[Resource]:
        return await list_resources()

    @app.list_resource_templates()
    async def _list_resource_templates() -> list[ResourceTemplate]:
        return await list_resource_templates()

    @app.read_resource()
    async def _read_resource(uri: Any) -> str:
        return await read_resource(uri)
