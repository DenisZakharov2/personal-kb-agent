"""Память и сессии MCP-инструменты (Трек B2).

Обработчики: kb_remember, kb_recall, kb_forget, kb_summarize_session.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent
from pydantic import BaseModel, Field

from kb_agent.agents.mcp.helpers import _error_result, _ok_text
from kb_agent.agents.mcp.registry import ToolTier, register_tool
from kb_agent.agents.mcp.runtime import _runtime
from kb_agent.config import AppConfig
from kb_agent.core.memory import MemoryEngine
from kb_agent.storage.state import StateManager


class RememberInput(BaseModel):
    content: str = Field(description="Текст факта для сохранения")
    tags: list[str] = Field(default=[], description="Теги факта")
    importance: int = Field(default=3, ge=1, le=5, description="Важность факта от 1 до 5")
    ttl_days: int | None = Field(default=0, ge=0, description="TTL в днях (0 — без ограничения)")
    session_id: str | None = Field(default=None, description="Идентификатор сессии")
    namespace: str = Field(default="default", max_length=64, description="Пространство имён памяти")
    agent_id: str | None = Field(
        default=None, max_length=128, description="Идентификатор агента-источника"
    )
    source_note_ids: list[str] = Field(default=[], description="note_id-источники факта")


class RecallInput(BaseModel):
    query: str = Field(description="Поисковый запрос по фактам и тегам")
    session_id: str | None = Field(default=None, description="Фильтр по сессии")
    current_session_id: str | None = Field(
        default=None, description="Текущая сессия для приоритета"
    )
    limit: int = Field(default=5, ge=1, le=20, description="Максимум результатов")
    min_importance: int = Field(default=1, ge=1, le=5, description="Минимальная важность (1–5)")
    include_kb: bool = Field(default=True, description="Искать также в основной базе знаний")
    namespace: str = Field(default="default", max_length=64, description="Пространство имён памяти")
    agent_id: str | None = Field(
        default=None, max_length=128, description="Идентификатор агента-источника факта"
    )


class ForgetInput(BaseModel):
    memory_id: str = Field(description="Идентификатор факта (memory_id)")


class SummarizeSessionInput(BaseModel):
    session_id: str = Field(description="Идентификатор сессии")


def _get_env() -> tuple[AppConfig, StateManager, Any]:
    return _runtime.get()


@register_tool(
    name="kb_remember",
    description="Сохранить факт в долговременную память агента (agent_memories).",
    tier=ToolTier.DIRECT_WRITE,
    input_model=RememberInput,
)
def kb_remember_handler(_ctx: Any, args: RememberInput) -> Any:
    _config, state, _llm = _get_env()
    content = args.content
    if not content:
        return _error_result("invalid_argument", "Поле 'content' обязательно")
    tags = args.tags if isinstance(args.tags, list) else []
    importance = int(args.importance or 3)
    ttl_days = args.ttl_days
    session_id = args.session_id
    memory_id = MemoryEngine(
        state, embedding_engine=_runtime.get_embedding_engine(_config)
    ).remember(
        content=content,
        tags=tags,
        importance=importance,
        session_id=session_id,
        ttl_days=ttl_days,
        namespace=args.namespace,
        agent_id=args.agent_id or "",
        source_note_ids=args.source_note_ids or None,
    )
    lines = [
        "## Факт сохранён в память агента",
        f"memory_id: {memory_id}",
        f"Важность: {importance}",
        f"Теги: {', '.join(tags) if tags else '—'}",
    ]
    if ttl_days:
        lines.append(f"TTL: {ttl_days} дней")
    if session_id:
        lines.append(f"Сессия: {session_id}")
    return _ok_text("\n".join(lines))


@register_tool(
    name="kb_recall",
    description="Вспомнить факты из долговременной памяти и (опционально) из базы знаний.",
    tier=ToolTier.READ_ONLY,
    input_model=RecallInput,
)
def kb_recall_handler(_ctx: Any, args: RecallInput) -> Any:
    config, state, _llm = _get_env()
    query = args.query
    if not query:
        return _error_result("invalid_argument", "Поле 'query' обязательно")
    session_id = args.session_id
    limit = max(1, min(args.limit, 20))
    min_importance = int(args.min_importance or 1)
    include_kb = args.include_kb
    current_session_id = args.current_session_id or None

    recalled = MemoryEngine(state, embedding_engine=_runtime.get_embedding_engine(config)).recall(
        query,
        session_id=session_id,
        current_session_id=current_session_id,
        limit=limit,
        min_importance=min_importance,
        include_kb=bool(include_kb),
        namespace=args.namespace,
        agent_id=args.agent_id,
    )
    memories = recalled["memories"]
    lines = [f"## Воспоминания по запросу: {query}", f"Найдено: {len(memories)}", ""]
    for m in memories:
        tags = m.get("tags") or ""
        tag_list = [t.strip() for t in tags.split(",") if t.strip()]
        content = m.get("content") or ""
        lines.append(f"- [{m['memory_id']}] {content[:200]}{'…' if len(content) > 200 else ''}")
        if tag_list:
            lines.append(f"    теги: {', '.join(tag_list)} | важность: {m['importance']}")
        if m.get("session_id"):
            lines.append(f"    сессия: {m['session_id']}")
    if not memories:
        lines.append("Воспоминаний не найдено.")
    kb_hits = recalled["kb_notes"]
    if include_kb:
        lines.append("")
        lines.append(f"## Из базы знаний: {len(kb_hits)}")
        for note in kb_hits:
            title = note.get("title") or "(без названия)"
            lines.append(f"- [{note.get('note_id', '')}] {title}")
    import json as _json

    structured = {
        "query": query,
        "memories": [
            {
                "memory_id": m.get("memory_id"),
                "content": m.get("content") or "",
                "tags": [t.strip() for t in str(m.get("tags") or "").split(",") if t.strip()],
                "importance": m.get("importance"),
                "session_id": m.get("session_id"),
                "semantic_score": m.get("semantic_score"),
            }
            for m in memories
        ],
        "kb_notes": [
            {
                "note_id": note.get("note_id", ""),
                "title": note.get("title") or "",
                "topic": note.get("topic") or "",
            }
            for note in kb_hits
        ],
    }
    lines.append("")
    lines.append("```json")
    lines.append(_json.dumps(structured, ensure_ascii=False, indent=2))
    lines.append("```")
    return _ok_text("\n".join(lines))


@register_tool(
    name="kb_forget",
    description="Удалить факт из долговременной памяти по memory_id.",
    tier=ToolTier.DIRECT_WRITE,
    input_model=ForgetInput,
)
def kb_forget_handler(_ctx: Any, args: ForgetInput) -> Any:
    _config, state, _llm = _get_env()
    target_id = args.memory_id
    if not target_id:
        return _error_result("invalid_argument", "Поле 'memory_id' обязательно")
    deleted = state.forget_memory(str(target_id))
    if deleted:
        return _ok_text(f"Факт {target_id} удалён из памяти.")
    return _error_result("not_found", f"Факт с memory_id={target_id} не найден")


@register_tool(
    name="kb_summarize_session",
    description="Суммаризировать факты сессии агента через LLM.",
    tier=ToolTier.DIRECT_WRITE,
    input_model=SummarizeSessionInput,
)
def kb_summarize_session_handler(_ctx: Any, args: SummarizeSessionInput) -> Any:
    _config, state, llm = _get_env()
    session_id = str(args.session_id or "").strip()
    if not session_id:
        return _error_result("invalid_argument", "Поле 'session_id' обязательно")
    try:
        summary_text = MemoryEngine(state, llm=llm).summarize_session(session_id)
    except ValueError as exc:
        return _error_result("invalid_argument", str(exc))
    except Exception as exc:
        import logging

        logging.getLogger("kb_agent.mcp.tools_memory").exception("Ошибка суммаризации сессии")
        return _error_result("internal_error", f"Ошибка суммаризации сессии: {exc}")
    return (
        [TextContent(type="text", text=summary_text)],
        {"session_id": session_id, "summary": summary_text},
    )
