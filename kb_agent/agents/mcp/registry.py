"""Декларативный реестр MCP-инструментов (Трек B2).

Предоставляет:
- :class:`ToolTier` — уровень прав инструмента (read_only / direct_write / pending_write).
- :class:`ToolSpec` — спецификация инструмента (имя, описание, уровень прав, Pydantic-модель ввода).
- :func:`register_tool` — декоратор для регистрации обработчика.
- :data:`REGISTRY` — глобальный реестр ``{name: ToolSpec}``.

Диспетчер ``handle_call_tool``:
1. Проверяет ``_limiter.allow(name)``.
2. Ищет ``spec = REGISTRY.get(name)`` → иначе ``unknown_tool``.
3. Валидирует ``args = spec.input_model.model_validate(arguments or {})`` → иначе ``validation_error``.
4. Выполняет ``spec.handler(ctx, args)`` через ``run_in_executor``.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from typing import Any, TypeVar

from mcp.types import Tool, ToolAnnotations
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
ToolHandler = Callable[[Any, T], Any]


class ToolTier(str, Enum):
    READ_ONLY = "read_only"
    DIRECT_WRITE = "direct_write"
    PENDING_WRITE = "pending_write"


class ToolSpec:
    """Спецификация одного MCP-инструмента."""

    __slots__ = (
        "annotations",
        "description",
        "handler",
        "input_model",
        "name",
        "output_schema",
        "tier",
    )

    def __init__(
        self,
        *,
        name: str,
        description: str,
        tier: ToolTier,
        input_model: type[BaseModel],
        output_schema: dict[str, Any] | None = None,
        annotations: Any | None = None,
        handler: ToolHandler | None = None,
    ) -> None:
        self.name = name
        self.description = description
        self.tier = tier
        self.input_model = input_model
        self.output_schema = output_schema
        if annotations is None:
            if tier == ToolTier.READ_ONLY:
                annotations = ToolAnnotations(
                    readOnlyHint=True, destructiveHint=False, idempotentHint=True
                )
            else:
                annotations = ToolAnnotations(
                    readOnlyHint=False, destructiveHint=False, idempotentHint=False
                )
        self.annotations = annotations
        self.handler = handler

    def to_tool(self) -> Any:
        """Превращает Spec в ``mcp.types.Tool`` (вызывается при build списка)."""
        from mcp.types import ToolAnnotations

        input_schema = self.input_model.model_json_schema()
        input_schema["additionalProperties"] = False
        return Tool(
            name=self.name,
            description=self.description,
            inputSchema=input_schema,
            outputSchema=self.output_schema,
            annotations=self.annotations or ToolAnnotations(),
        )


_REGISTRY: dict[str, ToolSpec] = {}


def register_tool(
    *,
    name: str,
    description: str,
    tier: ToolTier,
    input_model: type[BaseModel],
    output_schema: dict[str, Any] | None = None,
    annotations: Any | None = None,
) -> Callable[[ToolHandler], ToolHandler]:
    """Декоратор регистрации MCP-инструмента.

    Пример::

        @register_tool(
            name="kb_search",
            description="Поиск по заметкам",
            tier=ToolTier.READ_ONLY,
            input_model=SearchInput,
        )
        async def handle_kb_search(ctx, args: SearchInput) -> Any: ...
    """

    def decorator(handler: ToolHandler) -> ToolHandler:
        spec = ToolSpec(
            name=name,
            description=description,
            tier=tier,
            input_model=input_model,
            output_schema=output_schema,
            annotations=annotations,
            handler=handler,
        )
        _REGISTRY[name] = spec
        return handler

    return decorator


def REGISTRY() -> dict[str, ToolSpec]:
    """Возвращает глобальный реестр инструментов (имя → ToolSpec)."""
    return _REGISTRY


def registry_keys() -> list[str]:
    return sorted(_REGISTRY.keys())


def get_spec(name: str) -> ToolSpec | None:
    return _REGISTRY.get(name)
