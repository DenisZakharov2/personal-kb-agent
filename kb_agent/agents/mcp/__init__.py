"""Модульный MCP-сервер `kb-agent` (Трек B2).

Пакет заменяет монолитный ``kb_agent/agents/mcp_server.py`` на декларативный
реестр инструментов с Pydantic-схемами ввода. ``mcp_server.py`` остаётся
тонким реэкспортом для 100% обратной совместимости.

Импорт всех модулей инструментов регистрирует их в реестре через
декоратор ``@register_tool``.
"""

from kb_agent.agents.mcp import (
    tools_admin,
    tools_agent_write,
    tools_context_pack,
    tools_generation,
    tools_graph,
    tools_memory,
    tools_proactive,
    tools_search,
)
from kb_agent.agents.mcp.helpers import _error_result, _ok_text, _wrap_untrusted_note
from kb_agent.agents.mcp.prompts import (
    get_prompt,
    list_prompts,
    register_prompts_handlers,
)
from kb_agent.agents.mcp.prompts import (
    get_prompt as _get_prompt,
)
from kb_agent.agents.mcp.prompts import (
    list_prompts as _list_prompts,
)
from kb_agent.agents.mcp.registry import REGISTRY, ToolSpec, ToolTier, register_tool
from kb_agent.agents.mcp.resources import (
    list_resource_templates,
    list_resources,
    read_resource,
    register_resources_handlers,
)
from kb_agent.agents.mcp.resources import (
    list_resource_templates as _list_resource_templates,
)
from kb_agent.agents.mcp.resources import (
    list_resources as _list_resources,
)
from kb_agent.agents.mcp.resources import (
    read_resource as _read_resource,
)
from kb_agent.agents.mcp.runtime import _Runtime, reset_runtime
from kb_agent.agents.mcp.server import app, handle_call_tool, handle_list_tools, main

__all__ = [
    "REGISTRY",
    "ToolSpec",
    "ToolTier",
    "_Runtime",
    "_error_result",
    "_get_prompt",
    "_list_prompts",
    "_list_resource_templates",
    "_list_resources",
    "_ok_text",
    "_read_resource",
    "_wrap_untrusted_note",
    "app",
    "get_prompt",
    "handle_call_tool",
    "handle_list_tools",
    "list_prompts",
    "list_resource_templates",
    "list_resources",
    "main",
    "read_resource",
    "register_prompts_handlers",
    "register_resources_handlers",
    "register_tool",
    "reset_runtime",
    "tools_admin",
    "tools_agent_write",
    "tools_context_pack",
    "tools_generation",
    "tools_graph",
    "tools_memory",
    "tools_proactive",
    "tools_search",
]
