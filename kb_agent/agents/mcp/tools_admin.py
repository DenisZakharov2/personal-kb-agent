"""Административные MCP-инструменты (Трек B2).

Обработчики: kb_add_source, kb_remove_source, kb_enable_source,
kb_update_profile, kb_revert_prompt, kb_reject_proposal, kb_propose_merge.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from kb_agent.agents.mcp.helpers import _error_result, _ok_text
from kb_agent.agents.mcp.registry import ToolTier, register_tool
from kb_agent.agents.mcp.runtime import _runtime
from kb_agent.config import AppConfig
from kb_agent.sources.registry import normalize_source
from kb_agent.storage.pending import PendingManager
from kb_agent.storage.state import StateManager

# Allowlist хостов для источников (перенесено из mcp_server.py).
ALLOWED_SOURCE_HOSTS = {
    "t.me",
    "www.t.me",
    "telegram.me",
    "www.telegram.me",
    "youtube.com",
    "www.youtube.com",
    "youtu.be",
    "www.youtu.be",
}
ALLOWED_HOSTS = ALLOWED_SOURCE_HOSTS


def _is_source_url_allowed(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    return host in ALLOWED_SOURCE_HOSTS or host.endswith((".t.me", ".youtube.com", ".youtu.be"))


class AddSourceInput(BaseModel):
    source_type: str = Field(
        description="Тип источника (telegram/youtube/rss/web/email/local_files/x)"
    )
    channel: str = Field(description="Идентификатор канала/URL")
    enabled: bool = Field(default=True, description="Активен ли источник сразу")


class RemoveSourceInput(BaseModel):
    source_id: str = Field(description="Идентификатор источника")


class EnableSourceInput(BaseModel):
    source_id: str = Field(description="Идентификатор источника")
    enabled: bool = Field(description="Включить или выключить источник")


class UpdateProfileInput(BaseModel):
    updates: dict = Field(description="Поля профиля для обновления")


class RevertPromptInput(BaseModel):
    prompt_name: str = Field(description="Имя промпта (например, agent_prompt)")
    version: int | None = Field(default=None, description="Версия для отката")


class RejectProposalInput(BaseModel):
    proposal_id: str = Field(description="ID предложения из kb_list_proposals")
    reason: str = Field(default="", description="Причина отклонения")


class ProposeMergeInput(BaseModel):
    keep_note_id: str = Field(description="ID основной заметки")
    drop_note_id: str = Field(description="ID заметки-дубля (заархивируется)")
    reason: str = Field(default="", description="Причина слияния")


def _get_env() -> tuple[AppConfig, StateManager, Any]:
    return _runtime.get()


@register_tool(
    name="kb_add_source",
    description="Создать pending-запрос на добавление источника. Требует подтверждения через `kb-agent confirm <change_id>`.",
    tier=ToolTier.PENDING_WRITE,
    input_model=AddSourceInput,
)
def kb_add_source_handler(_ctx: Any, args: AddSourceInput) -> Any:
    config, state, _llm = _get_env()
    source_type = args.source_type
    channel = args.channel
    enabled = bool(args.enabled)
    try:
        source_id, channel, source_type = normalize_source(source_type, channel)
    except ValueError as exc:
        return _error_result("invalid_argument", str(exc))

    if source_type in ("telegram", "youtube"):
        if not _is_source_url_allowed(channel):
            return _error_result(
                "invalid_argument",
                f"URL не в allowlist источников: {channel}. "
                f"Разрешённые хосты: {', '.join(sorted(ALLOWED_HOSTS))}",
            )
    elif source_type == "x":
        x_host = (urlparse(channel).hostname or "").lower()
        if x_host not in (
            "x.com",
            "www.x.com",
            "twitter.com",
            "mobile.twitter.com",
        ):
            return _error_result("invalid_argument", f"Недопустимый хост X/Twitter: {channel}")
    elif source_type in ("rss", "web"):
        from kb_agent.utils.net_security import UnsafeURLError, validate_public_url

        try:
            validate_public_url(channel, resolve_dns=False)
        except UnsafeURLError as exc:
            return _error_result("invalid_argument", str(exc))
    elif source_type == "local_files":
        import os as _os
        from pathlib import Path as _Path

        resolved_local = _Path(channel).expanduser().resolve()
        roots_env = _os.environ.get("KB_LOCAL_SOURCES_ROOT", "").strip()
        if roots_env:
            allowed_roots = [_Path(roots_env).expanduser().resolve()]
        else:
            allowed_roots = [_Path.home().resolve(), config.data_dir.resolve()]
        if not any(resolved_local.is_relative_to(r) for r in allowed_roots):
            return _error_result(
                "invalid_argument",
                f"Локальный путь вне разрешённой корневой директории: {channel}",
            )
        forbidden_parts = {".ssh", ".gnupg", ".aws", ".kube", ".env", ".config"}
        if any(part in forbidden_parts for part in resolved_local.parts):
            return _error_result(
                "forbidden",
                f"Доступ к чувствительной системной директории запрещён: {channel}",
            )
    elif source_type == "email" and any(ch in channel for ch in ("\r", "\n", "\x00")):
        return _error_result("invalid_argument", "Недопустимые символы в имени IMAP-папки")

    pm = PendingManager(state, config)
    change_id = pm.create_change(
        action="add_source",
        entity_type="source",
        entity_id=source_id,
        parameters={
            "source_id": source_id,
            "source_type": source_type,
            "channel": channel,
            "enabled": enabled,
        },
    )
    lines = [
        "## Pending-запрос на добавление источника",
        f"change_id: {change_id}",
        f"Источник: {source_type} — {channel}",
        f"source_id: {source_id}",
        f"Активен: {enabled}",
        "",
        "Статус: pending (ожидает подтверждения)",
        "Чтобы применить, выполните команду человека: `kb-agent confirm <change_id>`.",
    ]
    return _ok_text("\n".join(lines))


@register_tool(
    name="kb_remove_source",
    description="Создать pending-запрос на удаление источника.",
    tier=ToolTier.PENDING_WRITE,
    input_model=RemoveSourceInput,
)
def kb_remove_source_handler(_ctx: Any, args: RemoveSourceInput) -> Any:
    config, state, _llm = _get_env()
    source_id = args.source_id
    if not source_id:
        return _error_result("invalid_argument", "Поле 'source_id' обязательно")
    pm = PendingManager(state, config)
    change_id = pm.create_change(
        action="remove_source",
        entity_type="source",
        entity_id=source_id,
        parameters={"source_id": source_id},
    )
    lines = [
        "## Pending-запрос на удаление источника",
        f"change_id: {change_id}",
        f"source_id: {source_id}",
        "",
        "Статус: pending (ожидает подтверждения)",
        "Чтобы применить, выполните команду человека: `kb-agent confirm <change_id>`.",
    ]
    return _ok_text("\n".join(lines))


@register_tool(
    name="kb_enable_source",
    description="Создать pending-запрос на включение/выключение источника.",
    tier=ToolTier.PENDING_WRITE,
    input_model=EnableSourceInput,
)
def kb_enable_source_handler(_ctx: Any, args: EnableSourceInput) -> Any:
    config, state, _llm = _get_env()
    source_id = args.source_id
    enabled = bool(args.enabled)
    if not source_id:
        return _error_result("invalid_argument", "Поле 'source_id' обязательно")
    pm = PendingManager(state, config)
    change_id = pm.create_change(
        action="enable_source",
        entity_type="source",
        entity_id=source_id,
        parameters={"source_id": source_id, "enabled": enabled},
    )
    lines = [
        f"## Pending-запрос на {'включение' if enabled else 'выключение'} источника",
        f"change_id: {change_id}",
        f"source_id: {source_id}",
        f"enabled: {enabled}",
        "",
        "Статус: pending (ожидает подтверждения)",
        "Чтобы применить, выполните команду человека: `kb-agent confirm <change_id>`.",
    ]
    return _ok_text("\n".join(lines))


@register_tool(
    name="kb_update_profile",
    description="Создать pending-запрос на обновление пользовательского профиля.",
    tier=ToolTier.PENDING_WRITE,
    input_model=UpdateProfileInput,
)
def kb_update_profile_handler(_ctx: Any, args: UpdateProfileInput) -> Any:
    config, state, _llm = _get_env()
    updates = args.updates
    if not isinstance(updates, dict):
        return _error_result("invalid_argument", "Поле 'updates' должно быть объектом.")
    pm = PendingManager(state, config)
    change_id = pm.create_change(
        action="update_profile",
        entity_type="profile",
        entity_id="user",
        parameters={"updates": updates},
    )
    lines = [
        "## Pending-запрос на обновление профиля",
        f"change_id: {change_id}",
        f"Поля для обновления: {', '.join(updates.keys())}",
        "",
        "Статус: pending (ожидает подтверждения)",
        "Чтобы применить, выполните команду человека: `kb-agent confirm <change_id>`.",
    ]
    return _ok_text("\n".join(lines))


@register_tool(
    name="kb_revert_prompt",
    description="Создать pending-запрос на откат системного промпта к предыдущей версии.",
    tier=ToolTier.PENDING_WRITE,
    input_model=RevertPromptInput,
)
def kb_revert_prompt_handler(_ctx: Any, args: RevertPromptInput) -> Any:
    config, state, _llm = _get_env()
    prompt_name = args.prompt_name
    version = args.version
    if not prompt_name:
        return _error_result("invalid_argument", "Поле 'prompt_name' обязательно")
    pm = PendingManager(state, config)
    change_id = pm.create_change(
        action="revert_prompt",
        entity_type="prompt",
        entity_id=prompt_name,
        parameters={"prompt_name": prompt_name, "version": version},
    )
    lines = [
        "## Pending-запрос на откат промпта",
        f"change_id: {change_id}",
        f"prompt_name: {prompt_name}",
        f"version: {version if version is not None else 'предыдущая'}",
        "",
        "Статус: pending (ожидает подтверждения)",
        "Чтобы применить, выполните команду человека: `kb-agent confirm <change_id>`.",
    ]
    return _ok_text("\n".join(lines))


@register_tool(
    name="kb_reject_proposal",
    description="Создать pending-запрос на отклонение предложения самоулучшения.",
    tier=ToolTier.PENDING_WRITE,
    input_model=RejectProposalInput,
)
def kb_reject_proposal_handler(_ctx: Any, args: RejectProposalInput) -> Any:
    config, state, _llm = _get_env()
    proposal_id = args.proposal_id
    reason = args.reason or ""
    if not proposal_id:
        return _error_result("invalid_argument", "Поле 'proposal_id' обязательно")
    pm = PendingManager(state, config)
    change_id = pm.create_change(
        action="reject_proposal",
        entity_type="proposal",
        entity_id=proposal_id,
        parameters={"proposal_id": proposal_id, "reason": reason},
    )
    lines = [
        "## Pending-запрос на отклонение предложения улучшения",
        f"change_id: {change_id}",
        f"proposal_id: {proposal_id}",
        f"причина: {reason or '(не указана)'}",
        "",
        "Статус: pending (ожидает подтверждения)",
        "Чтобы применить, выполните команду человека: `kb-agent confirm <change_id>`.",
    ]
    return _ok_text("\n".join(lines))


@register_tool(
    name="kb_propose_merge",
    description="Создать pending-запрос на слияние двух заметок.",
    tier=ToolTier.PENDING_WRITE,
    input_model=ProposeMergeInput,
)
def kb_propose_merge_handler(_ctx: Any, args: ProposeMergeInput) -> Any:
    config, state, _llm = _get_env()
    keep_id = str(args.keep_note_id or "").strip()
    drop_id = str(args.drop_note_id or "").strip()
    if not keep_id or not drop_id:
        return _error_result("invalid_argument", "Поля 'keep_note_id' и 'drop_note_id' обязательны")
    if keep_id == drop_id:
        return _error_result("invalid_argument", "keep_note_id и drop_note_id должны различаться")
    keep_note = state.get_note(keep_id)
    drop_note = state.get_note(drop_id)
    if keep_note is None or drop_note is None:
        return _error_result("not_found", "Одна из заметок не найдена")
    if keep_note.get("is_private") or drop_note.get("is_private"):
        return _error_result("forbidden", "Приватные заметки недоступны внешним агентам")
    reason = str(args.reason or "")
    pm_merge = PendingManager(state, config)
    merge_change_id = pm_merge.create_change(
        action="merge_notes",
        entity_type="note",
        entity_id=drop_id,
        parameters={"keep_note_id": keep_id, "drop_note_id": drop_id},
        diff=reason or None,
        created_by="mcp:kb_propose_merge",
    )
    return _ok_text(
        "## Pending-запрос на слияние заметок\n"
        f"change_id: {merge_change_id}\n"
        f"Оставить: {keep_id}\nЗаархивировать: {drop_id}\n"
        f"{'Причина: ' + reason if reason else ''}\n"
        "Статус: pending (ожидает подтверждения)\n"
        "Чтобы применить, выполните команду человека: "
        f"`kb-agent confirm {merge_change_id}`."
    )
