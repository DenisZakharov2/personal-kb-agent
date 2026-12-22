#!/usr/bin/env python3
"""Проверка промптов по новой модели (Трек B4).

``kb_agent/resources/prompts/`` — единственный источник правды для встроенных
дефолтных промптов (читаются через ``importlib.resources``).
``config/prompts/`` — опциональные пользовательские оверрайды: если файл
существует, используется он; иначе — встроенный ресурс.

Скрипт проверяет:
1. Каталог ``kb_agent/resources/prompts/`` существует и содержит все ожидаемые
   дефолтные промпты.
2. Любые файлы в ``config/prompts/`` (если каталог есть) — допустимые имена
   промптов (не обязательно идентичны ресурсам — это оверрайды пользователя).

Завершается с кодом 1 при проблемах.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RESOURCE_DIR = REPO_ROOT / "kb_agent" / "resources" / "prompts"
SOURCE_DIR = REPO_ROOT / "config" / "prompts"

# Ожидаемые имена дефолтных промптов (без расширения).
EXPECTED_PROMPTS = {
    "agent_prompt.md",
    "agent_prompt_en.md",
    "answer_prompt.md",
    "answer_prompt_en.md",
    "digest_prompt.md",
    "digest_prompt_en.md",
    "proactive_insight_prompt.md",
    "proactive_insight_prompt_en.md",
    "summarize_prompt.md",
    "summarize_prompt_en.md",
}


def main() -> int:
    if not RESOURCE_DIR.is_dir():
        print(f"✗ Не найден каталог {RESOURCE_DIR}", file=sys.stderr)
        return 1

    resource_files = {p.name for p in sorted(RESOURCE_DIR.glob("*.md"))}

    problems: list[str] = []

    # 1. Все ожидаемые дефолтные промпты должны быть в resources/prompts.
    missing = EXPECTED_PROMPTS - resource_files
    if missing:
        for name in sorted(missing):
            problems.append(f"{name}: отсутствует в kb_agent/resources/prompts/")

    # 2. Если config/prompts/ существует, его файлы должны быть допустимыми именами.
    if SOURCE_DIR.is_dir():
        source_files = {p.name for p in sorted(SOURCE_DIR.glob("*.md"))}
        unknown = source_files - EXPECTED_PROMPTS
        if unknown:
            for name in sorted(unknown):
                problems.append(
                    f"{name}: неожиданный файл в config/prompts/ (не в списке дефолтных промптов)"
                )
    else:
        print(f"ℹ Каталог {SOURCE_DIR} отсутствует — используются только встроенные ресурсы.")

    if problems:
        print("✗ Проблемы с промптами:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    print(f"✓ Промпты в порядке ({len(resource_files)} файлов в kb_agent/resources/prompts/)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
