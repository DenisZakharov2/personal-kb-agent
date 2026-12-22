"""Агрегированный инструмент ``kb_context_pack`` (Трек C3).

Собирает защищённый, ограниченный по токенам контекст для AI-агента за 1 MCP-вызов:

1. Гибридный поиск по note_chunks (FTS5 + векторный + RRF)
2. Релевантные факты из agent_memories (с приоритетом session_id)
3. Сущности графа и противоречия для отобранных заметок
4. Упаковка в бюджет max_tokens с дедупликацией

Возвращает structuredContent с метаданными цитирования.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from kb_agent.agents.mcp.helpers import _ok_text, _wrap_untrusted_note
from kb_agent.agents.mcp.registry import ToolTier, register_tool
from kb_agent.agents.mcp.runtime import _runtime
from kb_agent.core.embeddings import EmbeddingEngine
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.mcp.tools_context_pack")


class ContextPackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: str = Field(
        ...,
        min_length=2,
        max_length=1000,
        description="Описание текущей задачи агента",
    )
    max_tokens: int = Field(
        default=2000,
        ge=300,
        le=12000,
        description="Максимальный бюджет токенов",
    )
    session_id: str | None = Field(
        default=None,
        max_length=128,
        description="Идентификатор сессии для приоритета воспоминаний",
    )
    namespace: str = Field(
        default="default",
        max_length=64,
        description="Пространство имён памяти",
    )
    topic: str | None = Field(
        default=None,
        max_length=128,
        description="Фильтр по теме",
    )
    include_contradictions: bool = Field(
        default=True,
        description="Включать противоречия",
    )
    include_memories: bool = Field(
        default=True,
        description="Включать воспоминания",
    )


def _estimate_tokens(text: str) -> int:
    """Консервативная оценка токенов: max(1, len // 3)."""
    return max(1, len(text) // 3)


def _jaccard_overlap(a: str, b: str) -> float:
    """Jaccard-перекрытие между двумя текстами (по множеству слов)."""
    set_a = set(re.findall(r"\w+", a.lower()))
    set_b = set(re.findall(r"\w+", b.lower()))
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


def _slugify(text: str) -> str:
    """Простая нормализация для slug."""
    return re.sub(r"[^\w\s-]", "", text.lower()).strip().replace(" ", "-")[:80]


@register_tool(
    name="kb_context_pack",
    description="Собирает защищённый контекст для задачи агента за 1 вызов: поиск по заметкам, воспоминания, сущности и противоречия в бюджете токенов.",
    tier=ToolTier.READ_ONLY,
    input_model=ContextPackInput,
)
def kb_context_pack_handler(_ctx: Any, args: ContextPackInput) -> Any:
    _config, state, _llm = _runtime.get()
    engine = EmbeddingEngine(config=_config)

    task = args.task.strip()
    max_tokens = args.max_tokens
    session_id = args.session_id
    namespace = args.namespace
    topic = args.topic
    include_contradictions = args.include_contradictions
    include_memories = args.include_memories

    # Бюджет токенов по секциям.
    budget_notes = int(max_tokens * 0.65)
    budget_memories = int(max_tokens * 0.20)

    tokens_used = 0
    truncated = False

    # ------------------------------------------------------------------ 1. Поиск чанков заметок

    # Гибридный поиск (FTS5 + семантический + RRF) — через существующий поиск.
    # Используем semantic_search_chunks для получения чанков с эмбеддингами.

    # Семантический поиск по чанкам.
    try:
        chunk_hits = engine.semantic_search_chunks(
            state, task, limit=20, min_similarity=0.3, include_private=False
        )
    except Exception:
        logger.exception("Ошибка семантического поиска чанков")
        chunk_hits = []

    # Фильтр по теме.
    if topic:
        chunk_hits = [h for h in chunk_hits if h.get("topic") == topic]

    # Дедупликация: не более 2 чанков из одной заметки, Jaccard > 0.75 отбрасываются.
    seen_notes: dict[str, int] = {}
    selected_chunks: list[dict] = []
    for hit in chunk_hits:
        nid = str(hit.get("note_id") or "")
        if seen_notes.get(nid, 0) >= 2:
            continue
        text = hit.get("text") or hit.get("content") or ""
        if any(_jaccard_overlap(text, c.get("text", "")) > 0.75 for c in selected_chunks):
            continue
        seen_notes[nid] = seen_notes.get(nid, 0) + 1
        selected_chunks.append(hit)
        if len(selected_chunks) >= 12:
            break

    # Формируем блок заметок.
    notes_section: list[dict[str, Any]] = []
    for hit in selected_chunks:
        if tokens_used >= budget_notes:
            truncated = True
            break
        note_id = str(hit.get("note_id") or "")
        title = hit.get("title") or "Без названия"
        text = hit.get("text") or hit.get("content") or ""
        wrapped = _wrap_untrusted_note(text, note_id, title)
        tokens_used += _estimate_tokens(wrapped)
        notes_section.append(
            {
                "note_id": note_id,
                "title": title,
                "topic": hit.get("topic") or "",
                "score": float(hit.get("score") or hit.get("similarity") or 0.0),
                "source_url": hit.get("source_url") or hit.get("canonical_url") or "",
                "excerpt": wrapped,
            }
        )

    # ------------------------------------------------------------------ 2. Воспоминания
    memories_section: list[dict[str, Any]] = []
    if include_memories and tokens_used < max_tokens:
        try:
            memories = state.recall_memories(
                query=task,
                session_id=session_id,
                limit=10,
                min_importance=2,
                namespace=namespace,
                include_shared=True,
            )
        except Exception:
            logger.exception("Ошибка извлечения воспоминаний")
            memories = []
        for mem in memories:
            if tokens_used >= budget_memories + budget_notes:
                truncated = True
                break
            content = mem.get("content") or ""
            tokens_used += _estimate_tokens(content)
            memories_section.append(
                {
                    "memory_id": mem.get("memory_id") or "",
                    "content": content,
                    "importance": int(mem.get("importance") or 3),
                    "session_id": mem.get("session_id") or "",
                }
            )

    # ------------------------------------------------------------------ 3. Сущности и противоречия
    entities_section: list[str] = []
    contradictions_section: list[dict[str, Any]] = []
    if tokens_used < max_tokens:
        note_ids = [n["note_id"] for n in notes_section]
        for nid in note_ids:
            try:
                links = state.get_note_links(nid)
            except Exception:
                logger.exception("Не удалось получить ссылки заметки %s", nid)
                links = []
            for link in links:
                lt = link.get("link_type")
                target = link.get("target_note_id")
                if lt == "contradicts" and include_contradictions:
                    contradictions_section.append(
                        {
                            "source_note_id": nid,
                            "target_note_id": target,
                        }
                    )
                elif lt in ("related", "supports", "extends"):
                    ent = f"{nid} → {target} ({lt})"
                    if ent not in entities_section:
                        entities_section.append(ent)

    # ------------------------------------------------------------------ structuredContent
    structured = {
        "task": task,
        "budget": {
            "max_tokens": max_tokens,
            "tokens_used": tokens_used,
            "truncated": truncated,
        },
        "notes": notes_section,
        "memories": memories_section,
        "entities": entities_section,
        "contradictions": contradictions_section,
    }

    # Текстовое представление для content.
    text_parts = [f"## Контекст для задачи: {task}"]
    text_parts.append(f"Бюджет токенов: {tokens_used} / {max_tokens}")
    if truncated:
        text_parts.append("⚠ Контекст обрезан по бюджету токенов.")
    text_parts.append("")
    if notes_section:
        text_parts.append("### Релевантные заметки")
        for n in notes_section:
            text_parts.append(f"- [[{n['note_id']}|{n['title']}]] (score={n['score']:.2f})")
            text_parts.append(n["excerpt"])
            text_parts.append("")
    if memories_section:
        text_parts.append("### Воспоминания")
        for m in memories_section:
            text_parts.append(f"- [{m['importance']}] {m['content'][:200]}")
        text_parts.append("")
    if entities_section:
        text_parts.append("### Связанные сущности")
        text_parts.extend(f"- {e}" for e in entities_section[:10])
        text_parts.append("")
    if contradictions_section:
        text_parts.append("### Противоречия")
        for c in contradictions_section:
            text_parts.append(f"- {c['source_note_id']} contradicts {c['target_note_id']}")

    return (
        _ok_text("\n".join(text_parts)).model_dump()
        if False
        else _build_result(text="\n".join(text_parts), structured_content=structured)
    )


def _build_result(text: str, structured_content: dict[str, Any]) -> Any:
    """Строит CallToolResult с текстом и structuredContent."""
    from mcp.types import CallToolResult, TextContent

    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structuredContent=structured_content,
    )
