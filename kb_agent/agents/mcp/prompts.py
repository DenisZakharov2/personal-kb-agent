"""Встроенные MCP Prompts (Трек C2).

Реализует:
- ``list_prompts()`` — 4 аналитических сценария (kb_brief, kb_compare_positions,
  kb_find_gaps, kb_literature_review)
- ``get_prompt(name, arguments)`` — возврат системной инструкции для каждого сценария

Все промпты поддерживают ``lang`` (ru/en) и возвращают валидные GetPromptResult.
Регистрируются через ``register_prompts_handlers(app)`` из ``kb_agent.agents.mcp.server``.
"""

from __future__ import annotations

from typing import Any

from mcp.types import GetPromptResult, Prompt, PromptArgument, PromptMessage, TextContent

PROMPT_RU = {
    "kb_brief": """Вы — аналитический ассистент пользователя. Создайте краткий аналитический бриф по теме «{topic}» за период {period}.

Используйте только предоставленный контекст из базы знаний (kb_context_pack). Каждое утверждение поддерживайте цитатами в формате [[note_id|title]].

Структура брифа:
1. Ключевые тезисы (3–5 пунктов)
2. Основные аргументы «за» и «против»
3. Выявленные противоречия (если есть)
4. Рекомендации по дальнейшим действиям

Язык ответа: {lang}.""",
    "kb_compare_positions": """Вы — аналитический ассистент. Сравните разные точки зрения и противоречия по теме «{topic}» в базе знаний.

Используйте только предоставленный контекст. Для каждой позиции укажите:
- Суть позиции
- Поддерживающие аргументы с цитатами [[note_id|title]]
- Противоречивые позиции и связи contradicts
- Оценку уверенности (confidence)

Язык ответа: {lang}.""",
    "kb_find_gaps": """Вы — аналитический ассистент. Проанализируйте пробелы в базе знаний относительно цели пользователя.

Цель пользователя: {goal}

На основе предоставленного контекста укажите:
1. Что уже освещено в базе знаний
2. Какие темы/вопросы не освещены или освещены слабо
3. Какие источники стоит добавить
4. Приоритетность заполнения пробелов

Язык ответа: {lang}.""",
    "kb_literature_review": """Вы — исследовательский ассистент. Создайте структурированный обзор накопленных материалов по запросу: «{query}».

Используйте только предоставленный контекст. Для каждого источника укажите:
- note_id и заголовок [[note_id|title]]
- Дату и источник
- Ключевые утверждения с confidence
- Связи с другими материалами

Обязательно цитируйте каждый источник в формате [[note_id|title]].

Язык ответа: {lang}.""",
}

PROMPT_EN = {
    "kb_brief": """You are an analytical assistant for the user. Create a concise analytical brief on the topic “{topic}” for the period {period}.

Use only the provided context from the knowledge base (kb_context_pack). Support every statement with citations in the format [[note_id|title]].

Structure of the brief:
1. Key theses (3–5 points)
2. Main arguments “for” and “against”
3. Identified contradictions (if any)
4. Recommendations for further actions

Response language: {lang}.""",
    "kb_compare_positions": """You are an analytical assistant. Compare different viewpoints and contradictions on the topic “{topic}” in the knowledge base.

Use only the provided context. For each position specify:
- The essence of the position
- Supporting arguments with citations [[note_id|title]]
- Contradictory positions and contradicts links
- Confidence assessment

Response language: {lang}.""",
    "kb_find_gaps": """You are an analytical assistant. Analyze gaps in the knowledge base relative to the user's goal.

User's goal: {goal}

Based on the provided context indicate:
1. What is already covered in the knowledge base
2. Which topics/questions are not covered or weakly covered
3. Which sources should be added
4. Priority of filling gaps

Response language: {lang}.""",
    "kb_literature_review": """You are a research assistant. Create a structured review of accumulated materials for the query: “{query}”.

Use only the provided context. For each source specify:
- note_id and title [[note_id|title]]
- Date and source
- Key statements with confidence
- Connections to other materials

Cite every source in the format [[note_id|title]].

Response language: {lang}.""",
}

# Все зарегистрированные промпты с аргументами.
PROMPT_SPECS: dict[str, dict[str, Any]] = {
    "kb_brief": {
        "arguments": [
            PromptArgument(name="topic", description="Тема для анализа", required=True),
            PromptArgument(
                name="period", description="Период (weekly/monthly/all)", required=False
            ),
            PromptArgument(name="lang", description="Язык (ru/en)", required=False),
        ],
    },
    "kb_compare_positions": {
        "arguments": [
            PromptArgument(name="topic", description="Тема для сравнения позиций", required=True),
            PromptArgument(name="lang", description="Язык (ru/en)", required=False),
        ],
    },
    "kb_find_gaps": {
        "arguments": [
            PromptArgument(name="goal", description="Цель пользователя", required=True),
            PromptArgument(name="lang", description="Язык (ru/en)", required=False),
        ],
    },
    "kb_literature_review": {
        "arguments": [
            PromptArgument(
                name="query", description="Поисковый запрос для обзора литературы", required=True
            ),
            PromptArgument(name="lang", description="Язык (ru/en)", required=False),
        ],
    },
}


def _get_prompt_text(name: str, lang: str) -> str:
    """Возвращает текст промпта на указанном языке."""
    lang = (lang or "ru").lower()
    catalog = PROMPT_EN if lang == "en" else PROMPT_RU
    return catalog.get(name, catalog["kb_brief"])


async def list_prompts() -> list[Prompt]:
    """Возвращает список зарегистрированных MCP-промптов."""
    prompts: list[Prompt] = []
    for name, spec in PROMPT_SPECS.items():
        prompts.append(
            Prompt(
                name=name,
                description=f"MCP промпт: {name}",
                arguments=spec["arguments"],
            )
        )
    return prompts


async def get_prompt(name: str, arguments: dict[str, Any] | None) -> GetPromptResult:
    """Возвращает системную инструкцию для указанного промпта."""
    if name not in PROMPT_SPECS:
        raise ValueError(f"Неизвестный промпт: {name}")

    args = arguments or {}
    topic = str(args.get("topic", ""))
    period = str(args.get("period", "weekly"))
    goal = str(args.get("goal", ""))
    query = str(args.get("query", ""))
    lang = str(args.get("lang", "ru")).strip().lower()
    if lang not in ("ru", "en"):
        lang = "ru"

    template = _get_prompt_text(name, lang)
    content = template.format(topic=topic, period=period, goal=goal, query=query, lang=lang)

    return GetPromptResult(
        description=f"MCP промпт {name} на языке {lang}",
        messages=[
            PromptMessage(role="user", content=TextContent(type="text", text=content)),
        ],
    )


def register_prompts_handlers(app: Any) -> None:
    """Регистрирует хендлеры промптов на MCP-сервере."""

    @app.list_prompts()
    async def _list_prompts() -> list[Prompt]:
        return await list_prompts()

    @app.get_prompt()
    async def _get_prompt(name: str, arguments: dict[str, Any] | None = None) -> GetPromptResult:
        return await get_prompt(name, arguments)
