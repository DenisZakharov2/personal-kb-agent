"""Модульный MCP-сервер `kb-agent` (Трек B2).

Пакет заменяет монолитный ``kb_agent/agents/mcp_server.py`` на декларативный
реестр инструментов с Pydantic-схемами ввода. ``mcp_server.py`` остаётся
тонким реэкспортом для 100% обратной совместимости.

Импорт всех модулей инструментов регистрирует их в реестре через
декоратор ``@register_tool``.
"""


from kb_agent.agents.mcp import (
    tools_admin,
    tools_generation,
    tools_graph,
    tools_memory,
    tools_search,
)
from kb_agent.agents.mcp.helpers import _error_result, _ok_text, _wrap_untrusted_note
from kb_agent.agents.mcp.registry import REGISTRY, ToolSpec, ToolTier, register_tool
from kb_agent.agents.mcp.runtime import _Runtime
from kb_agent.agents.mcp.server import app, handle_call_tool, handle_list_tools, main, reset_runtime

__all__ = [
    "REGISTRY",
    "ToolSpec",
    "ToolTier",
    "_Runtime",
    "_error_result",
    "_ok_text",
    "_wrap_untrusted_note",
    "app",
    "handle_call_tool",
    "handle_list_tools",
    "main",
    "register_tool",
    "reset_runtime",
    "tools_admin",
    "tools_generation",
    "tools_graph",
    "tools_memory",
    "tools_search",
]
