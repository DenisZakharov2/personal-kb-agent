"""Точка входа MCP-сервера: ``app``, ``handle_list_tools``, ``handle_call_tool``, ``main`` (Трек B2).

Диспетчер использует декларативный реестр ``REGISTRY`` вместо монолитного
``_LIST_TOOLS`` + ``if/elif`` цепочки. ``handle_call_tool`` занимает < 40 строк.
"""

from __future__ import annotations

import asyncio
from typing import Any

from mcp.server import Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.types import ServerCapabilities, ToolsCapability
from pydantic import ValidationError

from kb_agent import __version__
from kb_agent.agents.mcp.helpers import _error_result
from kb_agent.agents.mcp.registry import REGISTRY, get_spec
from kb_agent.agents.mcp.runtime import run_in_executor
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.mcp.server")

app = Server("kb-agent")


@app.list_tools()
async def handle_list_tools() -> list[Any]:
    """Список доступных инструментов из реестра."""

    return [spec.to_tool() for spec in REGISTRY().values()]


@app.call_tool()
async def handle_call_tool(name: str, arguments: dict[str, Any] | None) -> Any:
    """Вызов инструмента без блокировки asyncio event loop.

    Синхронные операции SQLite, HTTP, LLM и ML-инференса выполняются в
    выделенном однопоточном worker-потоке (_runtime.get_executor()).
    """
    if arguments is None:
        arguments = {}

    # 1. Rate limiting (P0 security).
    from kb_agent.agents.mcp.runtime import _limiter

    if not _limiter.allow(name):
        return _error_result("rate_limited", "Слишком много запросов. Повторите позже.")

    # 2. Поиск инструмента в реестре.
    spec = get_spec(name)
    if spec is None:
        return _error_result("unknown_tool", f"Неизвестный инструмент: {name}")

    # 3. Валидация аргументов через Pydantic-модель ввода.
    try:
        args = spec.input_model.model_validate(arguments or {})
    except ValidationError as exc:
        return _error_result("invalid_argument", str(exc))
    except Exception as exc:
        logger.exception("Непредвиденная ошибка валидации аргументов инструмента %s", name)
        return _error_result("validation_error", str(exc))

    # 4. Выполнение в executor-потоке (без блокировки event loop).
    try:
        result = await run_in_executor(spec.handler, None, args)  # ctx=None для совместимости
    except ValidationError as exc:
        return _error_result("invalid_argument", str(exc))
    except Exception:
        logger.exception("Ошибка вызова MCP-инструмента %s", name)
        return _error_result("internal_error", f"Внутренняя ошибка инструмента {name}")
    return result


async def main() -> None:
    """Точка входа для MCP-сервера через stdio."""
    try:
        async with stdio_server() as (read_stream, write_stream):
            await app.run(
                read_stream,
                write_stream,
                InitializationOptions(
                    server_name="kb-agent",
                    server_version=__version__,
                    capabilities=ServerCapabilities(
                        tools=ToolsCapability(listChanged=False),
                    ),
                ),
            )
    finally:
        # Явно закрываем соединение с SQLite при завершении сервера.
        from kb_agent.agents.mcp.runtime import reset_runtime

        reset_runtime()


if __name__ == "__main__":
    asyncio.run(main())
