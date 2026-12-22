"""Генерация контента MCP-инструменты (Трек B2).

Обработчики: kb_digest, kb_moc.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from kb_agent.agents.mcp.helpers import _error_result, _ok_text
from kb_agent.agents.mcp.registry import ToolTier, register_tool
from kb_agent.agents.mcp.runtime import _runtime
from kb_agent.config import AppConfig
from kb_agent.core.digest import build_digest, build_moc
from kb_agent.storage.state import StateManager


class DigestInput(BaseModel):
    period: str = Field(default="daily", description="Период: daily / weekly / all")


class MocInput(BaseModel):
    topic: str | None = Field(default=None, description="Тема для MOC (без параметра — общий MOC)")
    all: bool = Field(default=False, description="MOC по каждой теме отдельными файлами")


def _get_env() -> tuple[AppConfig, StateManager, Any]:
    return _runtime.get()


@register_tool(
    name="kb_digest",
    description="Сформировать дайджест заметок за период и сохранить в vault/Digests/.",
    tier=ToolTier.DIRECT_WRITE,
    input_model=DigestInput,
)
def kb_digest_handler(_ctx: Any, args: DigestInput) -> Any:
    config, state, llm = _get_env()
    period = args.period or "daily"
    if period not in ("daily", "weekly", "all"):
        return _error_result(
            "invalid_argument",
            f"Неизвестный период: {period}. Ожидается daily/weekly/all.",
        )
    try:
        path = build_digest(
            state, llm, config, period=period, output="vault", include_private=False
        )
        return _ok_text(f"Дайджест сохранён: {path}")
    except Exception as exc:
        import logging

        logging.getLogger("kb_agent.mcp.tools_generation").exception(
            "Ошибка формирования дайджеста"
        )
        return _error_result("internal_error", f"Не удалось сформировать дайджест: {exc}")


@register_tool(
    name="kb_moc",
    description="Сформировать карту контента (MOC).",
    tier=ToolTier.DIRECT_WRITE,
    input_model=MocInput,
)
def kb_moc_handler(_ctx: Any, args: MocInput) -> Any:
    config, state, llm = _get_env()
    topic_arg = args.topic
    all_arg = bool(args.all)
    if topic_arg and all_arg:
        return _error_result("invalid_argument", "topic и all взаимоисключающи")
    try:
        moc_result = build_moc(
            state, llm, config, topic=topic_arg, all_topics=all_arg, include_private=False
        )
        if isinstance(moc_result, list):
            lines = [f"MOC сохранено файлов: {len(moc_result)}"]
            lines.extend(f"- {item}" for item in moc_result)
            return _ok_text("\n".join(lines))
        return _ok_text(f"MOC сохранён: {moc_result}")
    except Exception as exc:
        import logging

        logging.getLogger("kb_agent.mcp.tools_generation").exception("Ошибка формирования MOC")
        return _error_result("internal_error", f"Не удалось сформировать MOC: {exc}")
