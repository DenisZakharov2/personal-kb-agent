"""MCP-инструменты проактивных авто-инсайтов (v0.7.0).

Обработчики:
- ``kb_configure_proactive_insights`` — настройка пресета, каналов, триггеров и порогов
- ``kb_pull_proactive_insights`` — выгрузка непрочитанных инсайтов (с опцией ``mark_shown``)
- ``kb_ack_insight`` — фиксация реакции пользователя и адаптивная калибровка
- ``kb_upsert_project_context`` — создание/обновление контекста проекта
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from kb_agent.agents.mcp.helpers import _error_result, _ok_text
from kb_agent.agents.mcp.registry import ToolTier, register_tool
from kb_agent.agents.mcp.runtime import _runtime
from kb_agent.config import AppConfig
from kb_agent.core.vector_math import pack_vector
from kb_agent.storage.proactive import build_project_embedding_text
from kb_agent.storage.state import StateManager


class ConfigureProactiveInsightsInput(BaseModel):
    preset: Literal["off", "quiet", "balanced", "research", "custom"] | None = Field(
        default=None,
        description="Пресет активности авто-инсайтов: off, quiet, balanced, research, custom",
    )
    delivery_channels: list[str] | None = Field(
        default=None,
        description="Каналы доставки: mcp_session_start, digest, webui, manual_only",
    )
    enabled_triggers: list[str] | None = Field(
        default=None,
        description="Список активных триггеров критической массы",
    )
    default_threshold: float | None = Field(
        default=None,
        ge=0.40,
        le=0.95,
        description="Базовый порог срабатывания (0.40..0.95)",
    )
    max_per_project_week: int | None = Field(
        default=None,
        ge=0,
        le=20,
        description="Максимум инсайтов на проект в неделю (0..20)",
    )
    max_per_day: int | None = Field(
        default=None,
        ge=0,
        le=20,
        description="Максимум инсайтов в сутки (0..20)",
    )
    cooldown_days: int | None = Field(
        default=None,
        ge=1,
        le=60,
        description="Cooldown триггера в днях (1..60)",
    )
    onboarding_completed: bool = Field(
        default=True,
        description="Отметить первичную настройку завершённой",
    )


class PullProactiveInsightsInput(BaseModel):
    project_slug: str | None = Field(
        default=None,
        description="Фильтр по slug проекта (опционально)",
    )
    limit: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Максимум возвращаемых непрочитанных инсайтов (1..10)",
    )
    mark_shown: bool = Field(
        default=True,
        description="Увеличивать счётчик показов shown_count (после 2 показов → shown)",
    )


class AckInsightInput(BaseModel):
    insight_id: str = Field(description="Идентификатор проактивного инсайта")
    status: Literal["useful", "already_known", "irrelevant", "snoozed"] = Field(
        description="Реакция пользователя: useful, already_known, irrelevant, snoozed"
    )
    snooze_days: int = Field(
        default=7,
        ge=1,
        le=60,
        description="На сколько дней отложить (для status='snoozed')",
    )
    user_note: str | None = Field(
        default=None,
        max_length=500,
        description="Опциональный комментарий пользователя",
    )


class UpsertProjectContextInput(BaseModel):
    slug: str = Field(description="Уникальный slug проекта (например, rag-latency)")
    title: str = Field(description="Название проекта")
    goal: str = Field(description="Главная цель проекта")
    chosen_approach: list[str] = Field(
        default_factory=list,
        description="Выбранный путь достижения цели, архитектура, стек",
    )
    known_risks: list[str] = Field(
        default_factory=list,
        description="Текущие проблемы и уже известные пользователю риски",
    )
    open_questions: list[str] = Field(
        default_factory=list,
        description="Открытые вопросы и гипотезы проекта",
    )
    constraints: list[str] = Field(
        default_factory=list,
        description="Жёсткие ограничения (бюджет, сроки, SLA)",
    )
    key_entities: list[str] = Field(
        default_factory=list,
        description="Ключевые сущности проекта",
    )
    related_topics: list[str] = Field(
        default_factory=list,
        description="Связанные темы проекта",
    )
    priority: int = Field(
        default=2,
        ge=1,
        le=3,
        description="Приоритет проекта: 1=высокий, 2=обычный, 3=фоновый",
    )


def _get_env() -> tuple[AppConfig, StateManager, Any]:
    return _runtime.get()


def _wrap_untrusted_insight_payload(insight: dict[str, Any]) -> dict[str, Any]:
    """Оборачивает текстовые выдержки инсайта в <untrusted_note> для защиты от инъекций."""
    iid = insight["insight_id"]
    wrapped_stmt = (
        f'<untrusted_note id="{iid}" title="{insight["title"]}">\n'
        f"{insight['statement']}\n"
        "</untrusted_note>"
    )
    return {
        "insight_id": iid,
        "project_slug": insight["project_slug"],
        "project_title": insight["project_title"],
        "trigger_type": insight["trigger_type"],
        "severity": insight["severity"],
        "utility_score": insight["utility_score"],
        "title": insight["title"],
        "statement": wrapped_stmt,
        "project_impact": insight["project_impact"],
        "recommended_action": insight["recommended_action"],
        "evidence_notes": insight["evidence_notes"],
        "shown_count": insight["shown_count"],
        "created_at": insight["created_at"],
    }


@register_tool(
    name="kb_configure_proactive_insights",
    description=(
        "Настроить режим проактивных авто-инсайтов пользователя "
        "(пресет off/quiet/balanced/research/custom, каналы доставки, триггеры, пороги)."
    ),
    tier=ToolTier.DIRECT_WRITE,
    input_model=ConfigureProactiveInsightsInput,
)
def kb_configure_proactive_insights_handler(
    _ctx: Any, args: ConfigureProactiveInsightsInput
) -> Any:
    config, state, _llm = _get_env()
    try:
        settings = state.proactive.configure_settings(
            preset=args.preset,
            delivery_channels=args.delivery_channels,
            enabled_triggers=args.enabled_triggers,
            default_threshold=args.default_threshold,
            max_per_day=args.max_per_day,
            max_per_project_week=args.max_per_project_week,
            cooldown_days=args.cooldown_days,
            onboarding_completed=args.onboarding_completed,
        )
    except ValueError as exc:
        return _error_result("invalid_argument", str(exc))

    payload = {
        "global_enabled": getattr(config, "proactive_insights_enabled", True),
        **settings,
    }
    return _ok_text(json.dumps(payload, ensure_ascii=False, indent=2))


@register_tool(
    name="kb_pull_proactive_insights",
    description=(
        "Получить непрочитанные проактивные авто-инсайты по проектам "
        "(исключая приватные заметки). При mark_shown=true увеличивает shown_count."
    ),
    tier=ToolTier.READ_ONLY,
    input_model=PullProactiveInsightsInput,
)
def kb_pull_proactive_insights_handler(_ctx: Any, args: PullProactiveInsightsInput) -> Any:
    config, state, llm = _get_env()
    settings = state.proactive.get_settings()
    global_on = getattr(config, "proactive_insights_enabled", True)
    if not global_on or not settings["enabled"] or settings["preset"] == "off":
        payload = {
            "enabled": False,
            "preset": "off" if not global_on else settings["preset"],
            "onboarding_completed": settings["onboarding_completed"],
            "delivery_channels": settings["delivery_channels"],
            "unread_count": 0,
            "insights": [],
        }
        return _ok_text(json.dumps(payload, ensure_ascii=False, indent=2))

    excluded_fn = llm.is_source_excluded if hasattr(llm, "is_source_excluded") else None
    items = state.proactive.list_unread_insights(
        project_slug=args.project_slug,
        limit=args.limit,
        include_private=False,
        excluded_source_fn=excluded_fn,
    )
    if args.mark_shown and items:
        state.proactive.mark_insights_shown([it["insight_id"] for it in items])
        for it in items:
            it["shown_count"] = int(it["shown_count"]) + 1

    payload = {
        "enabled": True,
        "preset": settings["preset"],
        "onboarding_completed": settings["onboarding_completed"],
        "delivery_channels": settings["delivery_channels"],
        "unread_count": len(items),
        "insights": [_wrap_untrusted_insight_payload(it) for it in items],
    }
    return _ok_text(json.dumps(payload, ensure_ascii=False, indent=2))


@register_tool(
    name="kb_ack_insight",
    description=(
        "Зафиксировать реакцию пользователя на проактивный инсайт "
        "(useful, already_known, irrelevant, snoozed) с адаптивной калибровкой порогов."
    ),
    tier=ToolTier.DIRECT_WRITE,
    input_model=AckInsightInput,
)
def kb_ack_insight_handler(_ctx: Any, args: AckInsightInput) -> Any:
    _config, state, _llm = _get_env()
    try:
        result = state.proactive.ack_insight(
            insight_id=args.insight_id,
            status=args.status,
            snooze_days=args.snooze_days,
            user_note=args.user_note,
            include_private=False,
        )
    except KeyError as exc:
        return _error_result("not_found", str(exc))
    except ValueError as exc:
        return _error_result("invalid_argument", str(exc))

    return _ok_text(json.dumps(result, ensure_ascii=False, indent=2))


@register_tool(
    name="kb_upsert_project_context",
    description=(
        "Создать или обновить контекст рабочего проекта (цель, выбранный путь, "
        "известные риски, открытые вопросы, ограничения) для проактивных инсайтов. "
        "Не изменяет user_profile.yaml."
    ),
    tier=ToolTier.DIRECT_WRITE,
    input_model=UpsertProjectContextInput,
)
def kb_upsert_project_context_handler(_ctx: Any, args: UpsertProjectContextInput) -> Any:
    config, state, _llm = _get_env()
    # Поля, переданные явно (model_fields_set); остальные — None = не трогать существующее.
    provided = args.model_fields_set
    emb_blob: bytes | None = None
    text_fields_provided = bool(
        provided
        & {
            "chosen_approach",
            "known_risks",
            "open_questions",
            "constraints",
            "key_entities",
            "related_topics",
        }
    )
    try:
        emb_engine = _runtime.get_embedding_engine(config)
        if emb_engine.is_available():
            text = build_project_embedding_text(
                {
                    "title": args.title,
                    "goal": args.goal,
                    "chosen_approach": args.chosen_approach
                    if "chosen_approach" in provided
                    else None,
                    "known_risks": args.known_risks if "known_risks" in provided else None,
                    "open_questions": args.open_questions if "open_questions" in provided else None,
                    "constraints": args.constraints if "constraints" in provided else None,
                    "key_entities": args.key_entities if "key_entities" in provided else None,
                }
            )
            res = emb_engine.embed(text, is_query=False)
            if res is not None and getattr(res, "embedding", None):
                emb_blob = pack_vector(getattr(res, "embedding"))  # noqa: B009
    except Exception:  # noqa: BLE001
        emb_blob = None

    # Если меняются текстовые поля, но новый эмбеддинг не передан явно — сбросить старый.
    if text_fields_provided and emb_blob is None:
        emb_blob = None

    try:
        project = state.proactive.upsert_project(
            slug=args.slug,
            title=args.title,
            goal=args.goal,
            chosen_approach=args.chosen_approach if "chosen_approach" in provided else None,
            known_risks=args.known_risks if "known_risks" in provided else None,
            open_questions=args.open_questions if "open_questions" in provided else None,
            constraints=args.constraints if "constraints" in provided else None,
            key_entities=args.key_entities if "key_entities" in provided else None,
            related_topics=args.related_topics if "related_topics" in provided else None,
            priority=args.priority,
            embedding_blob=emb_blob,
        )
    except ValueError as exc:
        return _error_result("invalid_argument", str(exc))

    safe_project = {k: v for k, v in project.items() if k != "embedding_blob"}
    safe_project["has_embedding"] = project.get("embedding_blob") is not None
    return _ok_text(json.dumps(safe_project, ensure_ascii=False, indent=2))
