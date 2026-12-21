"""MCP-сервер для доступа внешних агентов к базе знаний.

Тонкий реэкспорт модульного пакета ``kb_agent.agents.mcp`` (Трек B2).
Все 27 инструментов зарегистрированы через декларативный реестр
``REGISTRY``. Сохраняет 100% обратную совместимость импортов
``from kb_agent.agents.mcp_server import ...``.
"""

from kb_agent.agents.mcp import (
    REGISTRY,
    ToolSpec,
    ToolTier,
    _error_result,
    _ok_text,
    _Runtime,
    _wrap_untrusted_note,
    app,
    handle_call_tool,
    handle_list_tools,
    main,
    register_tool,
    reset_runtime,
)
from kb_agent.agents.mcp.runtime import _runtime

# Backward-compat aliases (перенесены из старого mcp_server.py).
from kb_agent.agents.mcp.tools_admin import (
    ALLOWED_HOSTS,
    ALLOWED_SOURCE_HOSTS,
)
from kb_agent.agents.mcp.tools_admin import (
    _is_source_url_allowed as _is_url_allowed,
)
from kb_agent.agents.mcp.tools_search import (
    _SEARCH_INPUT_SCHEMA,
    ErrorOutput,
    InsightOutput,
    InsightsListOutput,
    MetricsOutput,
    NoteOutput,
    SearchItem,
    SearchOutput,
)
from kb_agent.config import load_config  # noqa: F401  (мокается тестами)
from kb_agent.core.embeddings import EmbeddingEngine  # noqa: F401  (мокается тестами)

__all__ = [
    "ALLOWED_HOSTS",
    "ALLOWED_SOURCE_HOSTS",
    "REGISTRY",
    "_SEARCH_INPUT_SCHEMA",
    "ErrorOutput",
    "InsightOutput",
    "InsightsListOutput",
    "MetricsOutput",
    "NoteOutput",
    "SearchItem",
    "SearchOutput",
    "ToolSpec",
    "ToolTier",
    "_Runtime",
    "_error_result",
    "_is_url_allowed",
    "_ok_text",
    "_runtime",
    "_wrap_untrusted_note",
    "app",
    "handle_call_tool",
    "handle_list_tools",
    "main",
    "register_tool",
    "reset_runtime",
]
