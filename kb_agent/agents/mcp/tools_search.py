"""Поисковые MCP-инструменты (Трек B2).

Обработчики: kb_search, kb_get_note, kb_get_insights, kb_sources_status,
kb_list_proposals, kb_get_proposal, kb_metrics, kb_semantic_search,
kb_hybrid_search, kb_ask_with_sources.
"""

from __future__ import annotations

from typing import Any

from kb_agent.agents.mcp.helpers import (
    _error_result,
    _search_item_from_hit,
    _wrap_untrusted_note,
)
from kb_agent.agents.mcp.registry import ToolTier, register_tool
from kb_agent.agents.mcp.runtime import _runtime
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.mcp.tools_search")

from mcp.types import TextContent

# ---------------------------------------------------------------------------
# Pydantic-модели ввода (перенесены из mcp_server.py)
# ---------------------------------------------------------------------------
from pydantic import BaseModel, Field

from kb_agent.config import AppConfig
from kb_agent.core.embeddings import EmbeddingEngine
from kb_agent.core.insights import InsightsEngine
from kb_agent.core.metrics import get_metrics
from kb_agent.core.search import SearchEngine
from kb_agent.processing.llm_client import LLMClient
from kb_agent.sources.registry import SourceRegistry
from kb_agent.storage.state import StateManager


class SearchInput(BaseModel):
    query: str = Field(description="Поисковый запрос")
    limit: int = Field(default=5, ge=1, le=20, description="Максимум результатов на страницу")
    cursor: int = Field(default=0, ge=0, description="Смещение для пагинации")


class NoteInput(BaseModel):
    note_id: str = Field(description="Идентификатор заметки")


class InsightsInput(BaseModel):
    pass


class SourcesStatusInput(BaseModel):
    pass


class ListProposalsInput(BaseModel):
    status: str = Field(default="proposed", description="Фильтр по статусу")


class GetProposalInput(BaseModel):
    proposal_id: str = Field(description="Идентификатор предложения")


class SemanticSearchInput(BaseModel):
    query: str = Field(description="Поисковый запрос на естественном языке")
    limit: int = Field(default=10, ge=1, le=50, description="Максимум результатов")
    min_similarity: float = Field(
        default=0.3, ge=0.0, le=1.0, description="Минимальное косинусное сходство"
    )


class HybridSearchInput(BaseModel):
    query: str = Field(description="Поисковый запрос на естественном языке")
    limit: int = Field(default=10, ge=1, le=50, description="Максимум результатов")
    min_similarity: float = Field(
        default=0.3, ge=0.0, le=1.0, description="Минимальное косинусное сходство"
    )
    fts_limit: int = Field(default=20, ge=1, le=100, description="Лимит для FTS5 части")
    alpha: float = Field(
        default=0.6, ge=0.0, le=1.0, description="Вес FTS в комбинированной оценке"
    )
    rerank: bool = Field(default=False, description="Переоценить выдачу cross-encoder")


class AskWithSourcesInput(BaseModel):
    query: str = Field(description="Вопрос на естественном языке")
    limit: int = Field(default=5, ge=1, le=20, description="Максимум заметок контекста")
    alpha: float = Field(default=0.6, ge=0.0, le=1.0, description="Вес FTS в гибридной оценке")


# JSON-схема ввода для kb_search (обратная совместимость с тестами)
_SEARCH_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Поисковый запрос"},
        "limit": {
            "type": "integer",
            "description": "Максимум результатов на страницу",
            "default": 5,
            "minimum": 1,
            "maximum": 20,
        },
        "cursor": {
            "type": "integer",
            "description": "Смещение для пагинации (0 — первая страница)",
            "default": 0,
            "minimum": 0,
        },
    },
    "required": ["query"],
    "additionalProperties": False,
}

_NOTE_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "note_id": {"type": "string", "description": "Идентификатор заметки"},
    },
    "required": ["note_id"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------------------
# Pydantic-модели вывода (перенесены из mcp_server.py)
# ---------------------------------------------------------------------------


class SearchItem(BaseModel):
    """Одна найденная заметка в структурированном ответе поиска."""

    note_id: str = Field(description="Идентификатор заметки")
    title: str = Field(description="Заголовок")
    snippet: str = Field(default="", description="Релевантный фрагмент вокруг совпадения")
    score: float = Field(default=0.0, description="Релевантность (0.0 - 1.0, выше — лучше)")
    source_id: str | None = Field(default=None, description="Идентификатор источника")
    external_id: str | None = Field(default=None, description="Внешний идентификатор")
    canonical_url: str | None = Field(default=None, description="URL источника")
    file_path: str | None = Field(default=None, description="Путь к файлу в vault")
    topic: str = Field(default="", description="Тема заметки")
    tags: list[str] = Field(default_factory=list, description="Теги")
    revision: int | None = Field(default=None, description="Ревизия заметки")
    content_hash: str | None = Field(default=None, description="Хэш содержимого")
    content_preview: str | None = Field(
        default=None, description="Превью содержимого заметки (до 500 символов)"
    )
    untrusted_content: bool = Field(
        default=False,
        description="Признак недоверенного контента",
    )
    is_private: bool = Field(
        default=False,
        description="Признак приватной заметки",
    )
    sensitivity: str = Field(
        default="public",
        description="Метка чувствительности: public, internal, private, secret",
    )
    relevance_reason: str = Field(
        default="",
        description="Объяснение релевантности",
    )
    entities: list[str] = Field(default_factory=list, description="Сущности заметки")
    key_claims: list[str] = Field(default_factory=list, description="Ключевые утверждения")
    confidence: float | None = Field(default=None, description="Уверенность суммаризации (0.0-1.0)")


class SearchOutput(BaseModel):
    """Структурированный ответ kb_search."""

    items: list[SearchItem] = Field(default_factory=list, description="Найденные заметки")
    next_cursor: int | None = Field(default=None, description="Курсор для следующей страницы")
    total: int = Field(default=0, description="Общее количество заметок по запросу")
    returned: int = Field(default=0, description="Сколько заметок в этой странице")
    has_more: bool = Field(default=False, description="Есть ли ещё страницы результата")


class NoteOutput(BaseModel):
    """Структурированный ответ kb_get_note."""

    note_id: str
    title: str
    content: str
    tags: str = ""
    topic: str = ""
    source_id: str | None = None
    external_id: str | None = None
    canonical_url: str | None = None
    file_path: str | None = None
    content_hash: str | None = None
    revision: int | None = None
    untrusted_content: bool = Field(default=False, description="Признак недоверенного контента")
    is_private: bool = Field(default=False, description="Признак приватной заметки")
    sensitivity: str = Field(default="public", description="Метка чувствительности")


class InsightOutput(BaseModel):
    statement: str
    link_type: str
    confidence: str
    evidence_note_ids: list[str]
    benefit: str


class InsightsListOutput(BaseModel):
    insights: list[InsightOutput]


class MetricsOutput(BaseModel):
    """Структурированный ответ kb_metrics."""

    notes_total: int = Field(description="Всего заметок")
    notes_archived: int = Field(description="Заархивированных заметок")
    queue_by_state: dict[str, int] = Field(description="Элементы очереди по состояниям")
    queue_new: int = Field(description="Элементов очереди в состоянии new")
    embeddings_indexed: int = Field(description="Заметок с эмбеддингами")
    embeddings_coverage: float = Field(description="Доля заметок с эмбеддингами (0.0-1.0)")
    memories_total: int = Field(description="Фактов в долговременной памяти агента")
    sessions_total: int = Field(description="Сессий агента")
    feedback_avg: float | None = Field(default=None, description="Средняя оценка feedback (1-5)")
    llm_latency_ms_avg: float | None = Field(
        default=None, description="Средняя латентность LLM-вызовов, мс"
    )
    digests_total: int = Field(description="Сформированных дайджестов")
    entities_total: int = Field(description="Сущностей в графе знаний")


class ErrorOutput(BaseModel):
    """Единая модель ошибки MCP (v0.7.6: error_code/retryable/hint + legacy code)."""

    code: str = Field(description="Код ошибки (legacy alias error_code)")
    error_code: str = Field(description="Машиночитаемый код ошибки")
    message: str = Field(description="Описание ошибки")
    retryable: bool = Field(default=False, description="Можно ли повторить запрос")
    hint: str = Field(default="", description="Что сделать для исправления ошибки")


_SCHEMA_OUTPUT = SearchOutput.model_json_schema()


# ---------------------------------------------------------------------------
# Обработчики
# ---------------------------------------------------------------------------


def _get_env() -> tuple[AppConfig, StateManager, LLMClient]:
    from kb_agent.agents.mcp.runtime import _runtime

    return _runtime.get()


@register_tool(
    name="kb_search",
    description="Поиск по заметкам базы знаний через FTS5 с релевантностью и пагинацией.",
    tier=ToolTier.READ_ONLY,
    input_model=SearchInput,
)
def kb_search_handler(_ctx: Any, args: SearchInput) -> Any:
    config, state, llm = _get_env()
    query = args.query or ""
    limit = max(1, min(args.limit, 20))
    cursor = max(0, args.cursor)

    engine = SearchEngine(config, state, llm)
    response = engine.search(
        query,
        limit=limit + 1,
        offset=cursor,
        include_private=False,
        generate_answer=False,
    )

    search_items: list[SearchItem] = []
    has_more = len(response.results) > limit
    for r in response.results[:limit]:
        prov_parts = []
        if r.source_id:
            prov_parts.append(f"источник={r.source_id}")
        if r.external_id:
            prov_parts.append(f"external_id={r.external_id}")
        if r.canonical_url:
            prov_parts.append(f"url={r.canonical_url}")
        if r.file_path:
            prov_parts.append(f"путь={r.file_path}")
        if r.revision is not None:
            prov_parts.append(f"rev={r.revision}")
        if r.content_hash:
            prov_parts.append(f"hash={r.content_hash[:12]}")
        untrusted = bool(r.canonical_url)
        search_items.append(
            SearchItem(
                note_id=r.note_id,
                title=r.title or "Без названия",
                snippet=r.snippet or "",
                score=r.score,
                source_id=r.source_id,
                external_id=r.external_id,
                canonical_url=r.canonical_url,
                file_path=r.file_path,
                topic=r.topic or "",
                tags=[t.strip() for t in (r.tags or "").split(",") if t.strip()],
                revision=r.revision,
                content_hash=r.content_hash,
                untrusted_content=untrusted,
                is_private=False,
                sensitivity="public",
                content_preview=r.content[:500] if r.content else None,
                entities=list(getattr(r, "entities", []) or []),
                key_claims=list(getattr(r, "key_claims", []) or []),
                confidence=getattr(r, "confidence", None),
            )
        )

    next_cursor = cursor + limit if has_more else None
    total = state.count(query, include_private=False)
    search_output = SearchOutput(
        items=search_items,
        next_cursor=next_cursor,
        total=total,
        returned=len(search_items),
        has_more=has_more,
    )

    lines = [
        f"## Результаты поиска: {query}",
        f"Найдено: {len(search_items)} (показано с {cursor})",
        "",
    ]
    for search_item in search_items:
        prov_parts = []
        if search_item.source_id:
            prov_parts.append(f"источник={search_item.source_id}")
        if search_item.external_id:
            prov_parts.append(f"external_id={search_item.external_id}")
        if search_item.canonical_url:
            prov_parts.append(f"url={search_item.canonical_url}")
        if search_item.file_path:
            prov_parts.append(f"путь={search_item.file_path}")
        if search_item.revision is not None:
            prov_parts.append(f"rev={search_item.revision}")
        if search_item.content_hash:
            prov_parts.append(f"hash={search_item.content_hash[:12]}")
        prov_text = f" [{', '.join(prov_parts)}]" if prov_parts else ""
        lines.append(
            f"- **{search_item.title}** (ID: {search_item.note_id}, "
            f"теги: {', '.join(search_item.tags)}, тема: {search_item.topic}, "
            f"score: {search_item.score:.2f}{prov_text})"
        )
        snippet = " ".join((search_item.snippet or "").split())[:300]
        if snippet:
            lines.append(f"  > {snippet}")
        preview = (search_item.content_preview or "").strip()
        if preview:
            lines.append(f"  Содержимое: {preview}")
    result_text = "\n".join(lines) if lines else "В базе недостаточно данных по вашему запросу."
    return [TextContent(type="text", text=result_text)], search_output.model_dump()


@register_tool(
    name="kb_get_note",
    description="Получение содержимого заметки по её ID.",
    tier=ToolTier.READ_ONLY,
    input_model=NoteInput,
)
def kb_get_note_handler(_ctx: Any, args: NoteInput) -> Any:
    _config, state, _llm = _get_env()
    note_id = args.note_id
    if not note_id:
        return _error_result("invalid_argument", "'note_id' is required")
    note = state.get_note(note_id)
    if note is None:
        return _error_result("not_found", f"Note with ID {note_id} not found")
    if bool(note.get("is_private", 0)):
        return _error_result(
            "forbidden",
            f"Note {note_id} is marked private (forbidden for external agents via MCP).",
        )

    note_output = NoteOutput(
        note_id=note["note_id"],
        title=note["title"] or "Без названия",
        content=note.get("content", "") or "",
        tags=note["tags"] or "",
        topic=note["topic"] or "",
        source_id=note.get("source_id"),
        external_id=note.get("external_id"),
        canonical_url=note.get("canonical_url"),
        file_path=note.get("file_path"),
        content_hash=note.get("content_hash"),
        revision=note.get("revision"),
        untrusted_content=bool(note.get("canonical_url")),
        is_private=False,
        sensitivity="public",
    )
    body_text = note_output.content or "Содержимое недоступно."
    if note_output.untrusted_content:
        body_text = _wrap_untrusted_note(body_text, note_output.note_id, note_output.title)
    lines = [
        f"## Заметка: {note_output.title}",
        f"ID: {note_output.note_id}",
        f"Теги: {note_output.tags or '—'}",
        f"Тема: {note_output.topic or '—'}",
        "",
        body_text,
    ]
    return [TextContent(type="text", text="\n".join(lines))], note_output.model_dump()


@register_tool(
    name="kb_get_insights",
    description="Получение инсайтов базы знаний (связи, повторяющиеся темы).",
    tier=ToolTier.READ_ONLY,
    input_model=InsightsInput,
)
def kb_get_insights_handler(_ctx: Any, args: InsightsInput) -> Any:
    config, state, _llm = _get_env()
    insights_engine = InsightsEngine(config, state)
    insights_response = insights_engine.get_insights(include_private=False)

    insights = [
        InsightOutput(
            statement=i.statement,
            link_type=i.link_type,
            confidence=i.confidence,
            evidence_note_ids=i.evidence_note_ids,
            benefit=i.benefit,
        )
        for i in insights_response.insights
    ]
    insights_output = {"insights": [i.model_dump() for i in insights]}
    lines = ["## Инсайты базы знаний", ""]
    for i, insight in enumerate(insights, 1):
        lines.append(f"{i}. {insight.statement}")
        lines.append(f"   Тип: {insight.link_type}, уверенность: {insight.confidence}")
        lines.append(f"   Доказательства: {', '.join(insight.evidence_note_ids)}")
        lines.append(f"   Польза: {insight.benefit}")
        lines.append("")
    result_text = "\n".join(lines) if lines else "Инсайтов пока нет."
    return [TextContent(type="text", text=result_text)], insights_output


@register_tool(
    name="kb_sources_status",
    description="Получение состояния (health) всех источников.",
    tier=ToolTier.READ_ONLY,
    input_model=SourcesStatusInput,
)
def kb_sources_status_handler(_ctx: Any, args: SourcesStatusInput) -> Any:
    config, state, _llm = _get_env()
    registry = SourceRegistry(sources_path=config.sources_file, state=state)
    sources = registry.list(enabled_only=False)
    source_items = [
        {
            "source_id": s.id,
            "source_type": s.type,
            "url": s.url,
            "enabled": s.enabled,
            "last_checked": s.last_checked,
            "last_updated": s.last_updated,
        }
        for s in sources
    ]
    enabled_count = sum(1 for s in sources if s.enabled)
    disabled_count = len(sources) - enabled_count
    lines = [
        "## Состояние источников",
        f"Всего: {len(sources)}, включено: {enabled_count}, выключено: {disabled_count}",
        "",
    ]
    for s in source_items:
        status = "✓ включён" if s["enabled"] else "✗ выключен"
        lines.append(f"- {s['source_id']} | {s['source_type']} | {s['url']} | {status}")
        if s["last_checked"]:
            lines.append(f"  Последняя проверка: {s['last_checked']}")
        if s["last_updated"]:
            lines.append(f"  Последнее обновление: {s['last_updated']}")
    result_text = "\n".join(lines) if lines else "Источников не найдено."
    output = {
        "total": len(sources),
        "enabled": enabled_count,
        "disabled": disabled_count,
        "sources": source_items,
    }
    return [TextContent(type="text", text=result_text)], output


@register_tool(
    name="kb_list_proposals",
    description="Список предложений по улучшению (self-improve).",
    tier=ToolTier.READ_ONLY,
    input_model=ListProposalsInput,
)
def kb_list_proposals_handler(_ctx: Any, args: ListProposalsInput) -> Any:
    _config, state, _llm = _get_env()
    status = args.status or "proposed"
    allowed = ("proposed", "confirmed", "applied", "rejected", "failed")
    if status not in allowed:
        return _error_result(
            "invalid_argument",
            f"Invalid status: {status}. Allowed: {', '.join(allowed)}.",
        )
    rows = state.list_proposals(status=status)
    proposal_items = [
        {
            "proposal_id": r["proposal_id"],
            "target": r["target"],
            "target_name": r["target_name"],
            "current_version": r["current_version"],
            "proposed_version": r["proposed_version"],
            "status": r["status"],
            "reason": r["reason"],
            "created_at": r["created_at"],
            "test_passed": bool(r["test_passed"]),
        }
        for r in rows
    ]
    lines = [
        f"## Предложения по улучшению (статус: {status}, количество: {len(proposal_items)})",
        "",
    ]
    for proposal_item in proposal_items:
        lines.append(
            f"- {proposal_item['proposal_id']} | "
            f"{proposal_item['target']} / {proposal_item['target_name']} | "
            f"v{proposal_item['current_version']} → {proposal_item['proposed_version']} | "
            f"{proposal_item['status']}"
        )
        if proposal_item["reason"]:
            lines.append(f"  Причина: {proposal_item['reason']}")
        lines.append(f"  Создано: {proposal_item['created_at']}")
    result_text = "\n".join(lines) if lines else f"Предложений со статусом '{status}' нет."
    return [TextContent(type="text", text=result_text)], {
        "status": status,
        "count": len(proposal_items),
        "proposals": proposal_items,
    }


@register_tool(
    name="kb_get_proposal",
    description="Детали одного предложения по улучшению по proposal_id.",
    tier=ToolTier.READ_ONLY,
    input_model=GetProposalInput,
)
def kb_get_proposal_handler(_ctx: Any, args: GetProposalInput) -> Any:
    _config, state, _llm = _get_env()
    proposal_id = args.proposal_id
    if not proposal_id:
        return _error_result("invalid_argument", "'proposal_id' is required")
    row = state.get_proposal(proposal_id)
    if row is None:
        return _error_result("not_found", f"Proposal with ID {proposal_id} not found")
    output = {
        "proposal_id": row["proposal_id"],
        "target": row["target"],
        "target_name": row["target_name"],
        "current_version": row["current_version"],
        "proposed_version": row["proposed_version"],
        "diff": row["diff"],
        "reason": row["reason"],
        "status": row["status"],
        "created_at": row["created_at"],
        "confirmed_at": row["confirmed_at"],
        "applied_at": row["applied_at"],
        "confirmed_by": row["confirmed_by"],
        "test_passed": bool(row["test_passed"]),
    }
    lines = [
        f"## Предложение: {row['proposal_id']}",
        f"Цель: {row['target']} / {row['target_name']}",
        f"Версия: {row['current_version']} → {row['proposed_version']}",
        f"Статус: {row['status']}",
        f"Причина: {row['reason']}",
        f"Создано: {row['created_at']}",
        f"Тест пройден: {bool(row['test_passed'])}",
    ]
    if row["diff"]:
        lines.append("")
        lines.append("### Diff")
        lines.append(row["diff"])
    result_text = "\n".join(lines)
    return [TextContent(type="text", text=result_text)], output


@register_tool(
    name="kb_metrics",
    description="Снимок метрик базы знаний.",
    tier=ToolTier.READ_ONLY,
    input_model=SourcesStatusInput,
    output_schema=MetricsOutput.model_json_schema(),
)
def kb_metrics_handler(_ctx: Any, args: SourcesStatusInput) -> Any:
    _config, state, _llm = _get_env()
    try:
        metrics = MetricsOutput(**get_metrics(state)).model_dump()
    except Exception as exc:
        logger.exception("Ошибка получения метрик")
        return _error_result("internal_error", f"Failed to compute metrics: {exc}")
    text = "## Метрики базы знаний\n```json\n" + json_dumps(metrics) + "\n```"
    return (
        [TextContent(type="text", text=text)],
        metrics,
    )


@register_tool(
    name="kb_semantic_search",
    description="Семантический поиск заметок по смысловому сходству (эмбеддинги).",
    tier=ToolTier.READ_ONLY,
    input_model=SemanticSearchInput,
)
def kb_semantic_search_handler(_ctx: Any, args: SemanticSearchInput) -> Any:
    config, state, _llm = _get_env()
    query = args.query or ""
    if not query:
        return _error_result("invalid_argument", "'query' is required")
    limit = max(1, min(args.limit, 50))
    min_similarity = max(0.0, min(args.min_similarity, 1.0))
    from kb_agent.agents.mcp_server import EmbeddingEngine as _MEmbeddingEngine

    semantic_engine: EmbeddingEngine = (
        _runtime.get_embedding_engine(config)
        if _MEmbeddingEngine is EmbeddingEngine
        else _MEmbeddingEngine(config=config)
    )
    if not semantic_engine.is_available():
        return _error_result(
            "unavailable",
            "sentence-transformers is not installed. Install it: pip install sentence-transformers",
        )
    try:
        semantic_results = semantic_engine.semantic_search(
            state,
            query,
            limit=limit,
            min_similarity=min_similarity,
            include_private=False,
        )
        lines = [
            f"## Семантический поиск: {query}",
            f"Найдено: {len(semantic_results)}",
            "",
        ]
        semantic_items: list[Any] = []
        for hit in semantic_results:
            title = hit.get("title") or "(без названия)"
            sim = hit.get("similarity")
            sim_str = f" (сходство: {sim:.3f})" if sim is not None else ""
            lines.append(f"- [{hit['note_id']}] {title}{sim_str}")
            if hit.get("content"):
                preview = hit["content"][:200].replace("\n", " ")
                lines.append(f"  {preview}{'…' if len(hit['content']) > 200 else ''}")
            reason = (
                f"семантический поиск: cosine similarity={sim:.4f}"
                if sim is not None
                else "семантический поиск"
            )
            semantic_items.append(_search_item_from_hit(hit, reason))
        if not semantic_results:
            lines.append("Заметок не найдено.")

        return (
            [TextContent(type="text", text="\n".join(lines))],
            SearchOutput(
                items=semantic_items,
                next_cursor=None,
                total=len(semantic_items),
                returned=len(semantic_items),
                has_more=False,
            ).model_dump(),
        )
    except Exception as exc:
        logger.exception("Ошибка семантического поиска")
        return _error_result("internal_error", f"Semantic search error: {exc}")


@register_tool(
    name="kb_hybrid_search",
    description="Гибридный поиск: FTS5 + семантический поиск.",
    tier=ToolTier.READ_ONLY,
    input_model=HybridSearchInput,
)
def kb_hybrid_search_handler(_ctx: Any, args: HybridSearchInput) -> Any:
    config, state, _llm = _get_env()
    query = args.query or ""
    if not query:
        return _error_result("invalid_argument", "'query' is required")
    limit = max(1, min(args.limit, 50))
    min_similarity = max(0.0, min(args.min_similarity, 1.0))
    fts_limit = max(1, min(args.fts_limit, 100))
    alpha = max(0.0, min(1.0, args.alpha))
    from kb_agent.agents.mcp_server import EmbeddingEngine as _MEmbeddingEngine

    hybrid_engine: EmbeddingEngine = (
        _runtime.get_embedding_engine(config)
        if _MEmbeddingEngine is EmbeddingEngine
        else _MEmbeddingEngine(config=config)
    )
    if not hybrid_engine.is_available():
        return _error_result(
            "unavailable",
            "sentence-transformers is not installed. Install it: pip install sentence-transformers",
        )
    try:
        hybrid_results = hybrid_engine.hybrid_search(
            state,
            query,
            limit=limit,
            min_similarity=min_similarity,
            fts_limit=fts_limit,
            include_private=False,
            alpha=alpha,
        )
        if bool(args.rerank or getattr(config, "reranker_enabled", False)):
            from kb_agent.core.reranker import rerank_hits

            hybrid_results = rerank_hits(query, hybrid_results, _runtime.get_reranker(config))
        lines = [f"## Гибридный поиск: {query}", f"Найдено: {len(hybrid_results)}", ""]
        hybrid_items: list[Any] = []
        for hit in hybrid_results:
            title = hit.get("title") or "(без названия)"
            stype = hit.get("search_type", "?")
            sim = hit.get("similarity")
            sim_str = f" (сходство: {sim:.3f})" if sim is not None else ""
            lines.append(f"- [{hit['note_id']}] [{stype}] {title}{sim_str}")
            if hit.get("content"):
                preview = hit["content"][:200].replace("\n", " ")
                lines.append(f"  {preview}{'…' if len(hit['content']) > 200 else ''}")
            reason = f"гибридный поиск (alpha={alpha}): search_type={stype}"
            if sim is not None:
                reason += f", cosine similarity={sim:.4f}"
            if hit.get("score") is not None:
                reason += f", score={float(hit['score']):.4f}"
            hybrid_items.append(_search_item_from_hit(hit, reason))
        if not hybrid_results:
            lines.append("Заметок не найдено.")

        return (
            [TextContent(type="text", text="\n".join(lines))],
            SearchOutput(
                items=hybrid_items,
                next_cursor=None,
                total=len(hybrid_items),
                returned=len(hybrid_items),
                has_more=False,
            ).model_dump(),
        )
    except Exception as exc:
        logger.exception("Ошибка гибридного поиска")
        return _error_result("internal_error", f"Hybrid search error: {exc}")


@register_tool(
    name="kb_ask_with_sources",
    description="Вопрос → гибридный поиск → LLM-ответ с цитатами.",
    tier=ToolTier.READ_ONLY,
    input_model=AskWithSourcesInput,
)
def kb_ask_with_sources_handler(_ctx: Any, args: AskWithSourcesInput) -> Any:
    config, state, llm = _get_env()
    query = args.query or ""
    if not query:
        return _error_result("invalid_argument", "'query' is required")
    limit = max(1, min(args.limit, 20))
    alpha_value = max(0.0, min(1.0, args.alpha))
    ask_engine = SearchEngine(config, state, llm)
    result = ask_engine.ask_with_sources(
        query, limit=limit, alpha=alpha_value, include_private=False
    )
    lines = [f"## Вопрос: {query}", "", str(result.get("answer") or ""), ""]
    sources_list = result.get("sources") or []
    if sources_list:
        lines.append("## Источники:")
        for source in sources_list:
            lines.append(
                f"- [[{source['note_id']}|{source['title']}]] (score: {source['score']:.4f})"
            )
    return (
        [TextContent(type="text", text="\n".join(lines))],
        result,
    )


def json_dumps(obj: Any) -> str:
    import json as _json

    return _json.dumps(obj, ensure_ascii=False, indent=2)
