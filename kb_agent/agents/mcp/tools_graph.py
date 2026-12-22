"""Граф и сущности MCP-инструменты (Трек B2).

Обработчики: kb_get_entity, kb_graph_neighbors, kb_export_graph,
kb_detect_contradictions.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent
from pydantic import BaseModel, Field

from kb_agent.agents.mcp.helpers import _error_result, _ok_text
from kb_agent.agents.mcp.registry import ToolTier, register_tool
from kb_agent.agents.mcp.runtime import _runtime
from kb_agent.config import AppConfig
from kb_agent.core.contradictions import ContradictionDetector
from kb_agent.core.graph import graph_neighbors, write_graph_export
from kb_agent.storage.state import StateManager


class GetEntityInput(BaseModel):
    name: str = Field(description="Имя сущности (например, OpenAI)")


class GraphNeighborsInput(BaseModel):
    note_id: str = Field(description="ID исходной заметки")
    depth: int = Field(default=1, ge=1, le=3, description="Глубина обхода (1-3)")


class ExportGraphInput(BaseModel):
    format: str = Field(default="json", description="Формат: json или obsidian")


class DetectContradictionsInput(BaseModel):
    topic: str | None = Field(default=None, description="Тема для проверки (без параметра — все темы)")


def _get_env() -> tuple[AppConfig, StateManager, Any]:
    return _runtime.get()


@register_tool(
    name="kb_get_entity",
    description="Получить заметки, связанные с сущностью.",
    tier=ToolTier.READ_ONLY,
    input_model=GetEntityInput,
)
def kb_get_entity_handler(_ctx: Any, args: GetEntityInput) -> Any:
    _config, state, _llm = _get_env()
    entity_name = str(args.name or "").strip()
    if not entity_name:
        return _error_result("invalid_argument", "Поле 'name' обязательно")
    notes = state.get_notes_by_entity(entity_name, include_private=False)
    lines = [f"## Сущность: {entity_name}", f"Заметок: {len(notes)}", ""]
    for note in notes:
        lines.append(f"- [{note['note_id']}] {note.get('title') or 'Без названия'}")
    return (
        [TextContent(type="text", text="\n".join(lines))],
        {"entity": entity_name, "notes": notes},
    )


@register_tool(
    name="kb_graph_neighbors",
    description="Получить соседей заметки по графу знаний.",
    tier=ToolTier.READ_ONLY,
    input_model=GraphNeighborsInput,
)
def kb_graph_neighbors_handler(_ctx: Any, args: GraphNeighborsInput) -> Any:
    _config, state, _llm = _get_env()
    target_note_id = str(args.note_id or "").strip()
    if not target_note_id:
        return _error_result("invalid_argument", "Поле 'note_id' обязательно")
    target_note = state.get_note(target_note_id)
    if target_note is None:
        return _error_result("not_found", f"Заметка с ID {target_note_id} не найдена")
    if target_note.get("is_private"):
        return _error_result("forbidden", "Приватная заметка недоступна внешним агентам")
    depth = int(args.depth or 1)
    neighbors = graph_neighbors(state, target_note_id, depth=depth, include_private=False)
    lines = [
        f"## Соседи заметки {target_note_id}: {len(neighbors)}",
        "",
    ]
    for neighbor in neighbors:
        lines.append(
            f"- [{neighbor['note_id']}] {neighbor['title']} "
            f"({neighbor['relation']}, глубина {neighbor['depth']})"
        )
    return (
        [TextContent(type="text", text="\n".join(lines))],
        {"note_id": target_note_id, "neighbors": neighbors},
    )


@register_tool(
    name="kb_export_graph",
    description="Экспортировать граф знаний в vault/Graph/.",
    tier=ToolTier.DIRECT_WRITE,
    input_model=ExportGraphInput,
)
def kb_export_graph_handler(_ctx: Any, args: ExportGraphInput) -> Any:
    config, state, _llm = _get_env()
    output_format = str(args.format or "json")
    if output_format not in ("json", "obsidian"):
        return _error_result("invalid_argument", f"Неизвестный формат: {output_format}")
    try:
        graph_path = write_graph_export(
            state, config.vault_dir, output_format, include_private=False
        )
    except Exception as exc:
        import logging

        logging.getLogger("kb_agent.mcp.tools_graph").exception("Ошибка экспорта графа")
        return _error_result("internal_error", f"Ошибка экспорта графа: {exc}")
    return _ok_text(f"Граф экспортирован ({output_format}): {graph_path}")


@register_tool(
    name="kb_detect_contradictions",
    description="Найти противоречия между заметками темы.",
    tier=ToolTier.DIRECT_WRITE,
    input_model=DetectContradictionsInput,
)
def kb_detect_contradictions_handler(_ctx: Any, args: DetectContradictionsInput) -> Any:
    _config, state, llm = _get_env()
    topic = args.topic
    try:
        report = ContradictionDetector(state, llm).detect(
            topic=topic, include_private=False
        )
    except Exception as exc:
        import logging

        logging.getLogger("kb_agent.mcp.tools_graph").exception("Ошибка детектора противоречий")
        return _error_result("internal_error", f"Ошибка детектора противоречий: {exc}")
    lines = [
        f"Проверено заметок: {report['notes_checked']}",
        f"Найдено противоречий: {len(report['contradictions'])}",
        "",
    ]
    for item in report["contradictions"]:
        lines.append(f"- {item['note_id_1']} ↔ {item['note_id_2']}: {item['reason']}")
    return (
        [TextContent(type="text", text="\n".join(lines))],
        report,
    )
