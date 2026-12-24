"""Точка входа MCP-сервера: ``app``, ``handle_list_tools``, ``handle_call_tool``, ``main`` (Трек B2 + C).

Диспетчер использует декларативный реестр ``REGISTRY`` вместо монолитного
``_LIST_TOOLS`` + ``if/elif`` цепочки. ``handle_call_tool`` занимает < 40 строк.

Трек C добавляет:
- MCP Resources (list_resources, list_resource_templates, read_resource)
- MCP Prompts (list_prompts, get_prompt)
- Streamable HTTP транспорт (опционально, --transport http)
"""

from __future__ import annotations

import argparse
import asyncio
from typing import Any

from mcp.server import Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.types import (
    PromptsCapability,
    ResourcesCapability,
    ServerCapabilities,
    ToolsCapability,
)
from pydantic import ValidationError

from kb_agent import __version__
from kb_agent.agents.mcp.helpers import _error_result
from kb_agent.agents.mcp.prompts import register_prompts_handlers
from kb_agent.agents.mcp.registry import REGISTRY, get_spec
from kb_agent.agents.mcp.resources import register_resources_handlers
from kb_agent.agents.mcp.runtime import reset_runtime, run_in_executor
from kb_agent.utils.logger import setup_logger
from kb_agent.webui.security import is_loopback_host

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

    # 1. Поиск инструмента в реестре (до rate limit, чтобы защитить от unknown-tool DoS).
    spec = get_spec(name)
    if spec is None:
        return _error_result("unknown_tool", f"Unknown tool: {name}")

    # 2. Rate limiting (P0 security).
    from kb_agent.agents.mcp.runtime import _limiter

    if not _limiter.allow(name):
        return _error_result("rate_limited", "Too many requests. Please retry later.")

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
        return _error_result("internal_error", f"Internal error in tool {name}")
    return result


async def _run_stdio() -> None:
    """Запуск MCP-сервера через stdio."""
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
                        resources=ResourcesCapability(subscribe=False, listChanged=False),
                        prompts=PromptsCapability(listChanged=False),
                    ),
                ),
            )
    finally:
        reset_runtime()


def _build_init_options() -> InitializationOptions:
    """Формирует InitializationOptions для MCP-сервера (используется в HTTP-транспорте)."""
    return InitializationOptions(
        server_name="kb-agent",
        server_version=__version__,
        capabilities=ServerCapabilities(
            tools=ToolsCapability(listChanged=False),
            resources=ResourcesCapability(subscribe=False, listChanged=False),
            prompts=PromptsCapability(listChanged=False),
        ),
    )


async def _run_http(host: str, port: int) -> None:
    """Запуск MCP-сервера через Streamable HTTP (опционально, Трек C5).

    Безопасность:
      - Бинд только на loopback по умолчанию.
      - При не-loopback хосте обязателен KB_MCP_TOKEN.
      - Все запросы при заданном токене проверяют Authorization: Bearer <token>.
    """
    import hmac
    import os

    from mcp.server.streamable_http import StreamableHTTPServerTransport

    token = os.environ.get("KB_MCP_TOKEN", "").strip()

    # Инвариант безопасности: не-loopback без токена — запрет.
    is_loopback = is_loopback_host(host)
    if not is_loopback and not token:
        raise RuntimeError(
            "KB_MCP_TOKEN обязателен для не-loopback хоста. "
            "Установите переменную окружения KB_MCP_TOKEN."
        )

    def _verify_bearer(headers: dict[str, str]) -> bool:
        if not token:
            return True
        auth = headers.get("authorization") or headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            return False
        provided = auth[len("Bearer ") :]
        return hmac.compare_digest(provided, token)

    import anyio
    import uvicorn
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Mount

    transport = StreamableHTTPServerTransport(mcp_session_id=None)

    async def _asgi_mcp(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and token:
            raw_headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in scope.get("headers", [])
            }
            if not _verify_bearer(raw_headers):
                resp = JSONResponse({"error": "unauthorized"}, status_code=401)
                await resp(scope, receive, send)
                return
        await transport.handle_request(scope, receive, send)

    from starlette.middleware.trustedhost import TrustedHostMiddleware

    allowed_hosts = ["127.0.0.1", "localhost", "::1"]
    if host and host not in allowed_hosts and host not in ("0.0.0.0", "::"):
        allowed_hosts.append(host)
    extra_hosts = os.environ.get("KB_MCP_ALLOWED_HOSTS", "")
    for h in (x.strip() for x in extra_hosts.split(",") if x.strip()):
        if h not in allowed_hosts:
            allowed_hosts.append(h)

    starlette_app = Starlette(routes=[Mount("/mcp", app=_asgi_mcp)])
    starlette_app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)
    config = uvicorn.Config(starlette_app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)

    try:
        async with (
            transport.connect() as (read_stream, write_stream),
            anyio.create_task_group() as tg,
        ):
            tg.start_soon(
                app.run,
                read_stream,
                write_stream,
                _build_init_options(),
            )
            await server.serve()
            tg.cancel_scope.cancel()
    finally:
        reset_runtime()


async def main(transport: str = "stdio", host: str = "127.0.0.1", port: int = 8765) -> None:
    """Точка входа MCP-сервера.

    Args:
        transport: "stdio" (по умолчанию) или "http".
        host: Хост для HTTP-транспорта.
        port: Порт для HTTP-транспорта.
    """
    # Регистрируем ресурсы и промпты идемпотентно (защита от повторного вызова main).
    if not getattr(app, "_kb_handlers_registered", False):
        register_resources_handlers(app)
        register_prompts_handlers(app)
        setattr(app, "_kb_handlers_registered", True)  # noqa: B010 — динамический флаг на объекте Starlette App

    if transport == "http":
        await _run_http(host, port)
    else:
        await _run_stdio()


def cli_main() -> None:
    """CLI точка входа с аргументами --transport/--host/--port (Трек C5)."""
    parser = argparse.ArgumentParser(prog="kb-agent mcp-serve")
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="Транспорт MCP-сервера (по умолчанию stdio)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Хост для HTTP-транспорта (по умолчанию 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Порт для HTTP-транспорта (по умолчанию 8765)",
    )
    args = parser.parse_args()
    asyncio.run(main(transport=args.transport, host=args.host, port=args.port))


if __name__ == "__main__":
    asyncio.run(main())
