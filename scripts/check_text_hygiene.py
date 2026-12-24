"""Скрипт гигиены текста репозитория (L1-02).

Проверяет:
1. UTF-8/CP1252 mojibake («кракозябры» при двойном кодировании) во всех
   .md, .py, .yml, .yaml файлах (кроме docs/archive/, docs/history/, docs/audits/,
   CodereviewKB/, .git/, venv/, build/, dist/, scripts/legacy/).
2. Инородные Unicode-скрипты (хангыль, CJK, арабский, греческий) в комментариях/
   документации.
3. Смешение латиницы и кириллицы внутри одного слова (например, смешанное слово),
   за исключением идентификаторов с `_` / `-` и экранированных переносов (`\n`, `\t`).
4. Незакрытые Markdown-ссылки [...](... в конце .md-файлов (защита от обрывов).

Возвращает код 0, если дефектов нет, иначе — ненулевой код с путём и строкой.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

EXCLUDED_DIRS = {
    REPO_ROOT / "docs" / "archive",
    REPO_ROOT / "docs" / "history",
    REPO_ROOT / "docs" / "audits",
    REPO_ROOT / "CodereviewKB",
    REPO_ROOT / ".git",
    REPO_ROOT / ".venv",
    REPO_ROOT / "venv",
    REPO_ROOT / "build",
    REPO_ROOT / "dist",
    REPO_ROOT / "scripts" / "legacy",
}

EXTENSIONS = {".md", ".py", ".yml", ".yaml"}

# Настоящие mojibake-паттерны (двойное кодирование UTF-8→CP1252), без русских
# кавычек «» и других обычных символов.
MOJIBAKE_RE = re.compile(r"ð[\x9f\xad\xb0-\xbf]|þ|ÿ|Ð|Ñ|Â|Ã|\x8c|\x9c|\x8d|\x9d|\xa1|\xbf")

FOREIGN_SCRIPT_RE = re.compile(
    r"[\uAC00-\uD7AF\u1100-\u11FF\u3130-\u318F\uA960-\uA97F\uD7B0-\uD7FF"  # хангыль
    r"\u4E00-\u9FFF\u3400-\u4DBF\u3040-\u309F\u30A0-\u30FF"  # CJK
    r"\u0600-\u06FF\u0750-\u077F"  # арабский
    r"\u0900-\u097F"  # деванагари
    r"\u0370-\u03FF]"  # греческий
)

INLINE_CODE_RE = re.compile(r"`[^`]*`")

# Смешение латиницы и кириллицы внутри одного слова (без идентификаторов с _ / -).
MIXED_SCRIPT_WORD_RE = re.compile(
    r"\b(?![\w_-]*[\-_])(?:[^\W\d_]*[а-яА-ЯёЁ][^\W\d_]*[a-zA-Z]|[^\W\d_]*[a-zA-Z][^\W\d_]*[а-яА-ЯёЁ])[^\W\d_]*\b"
)

UNLINKED_MD_RE = re.compile(r"\[[^\]]*\]\([^)]*$")


def _is_excluded(path: Path) -> bool:
    try:
        resolved = path.resolve()
        root = REPO_ROOT.resolve()
        resolved.relative_to(root)
    except ValueError:
        return True
    for excluded in EXCLUDED_DIRS:
        try:
            resolved.relative_to(excluded.resolve())
            return True
        except ValueError:
            continue
    return False


_self_path = Path(__file__).resolve()
# Тестовые файлы, содержащие намеренные дефекты для проверки детекторов
# (не являются частью актуального кода v0.7.3).
EXCLUDED_FILES = {REPO_ROOT / "tests" / "test_v060_audit_fixes.py"}


def _iter_files() -> list[Path]:
    files: list[Path] = []
    for path in REPO_ROOT.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in EXTENSIONS:
            continue
        if _is_excluded(path) or path == _self_path or path in EXCLUDED_FILES:
            continue
        files.append(path)
    return sorted(files)


def check_mojibake(text: str, path: Path, line_no: int) -> list[str]:
    return [
        f"{path}:{line_no}: возможный mojibake: {m.group(0)!r}" for m in MOJIBAKE_RE.finditer(text)
    ]


def check_foreign_script(text: str, path: Path, line_no: int) -> list[str]:
    return [
        f"{path}:{line_no}: инородный Unicode-скрипт: {m.group(0)!r}"
        for m in FOREIGN_SCRIPT_RE.finditer(text)
    ]


def strip_inline_code(text: str) -> str:
    """Убирает inline-код в обратных кавычках, оставляя обычный текст строки."""
    return INLINE_CODE_RE.sub(" ", text)


def check_mixed_script(text: str, path: Path, line_no: int) -> list[str]:
    # Экранированные переносы строк (\n, \t, \r, \\) в исходном коде — не дефект.
    cleaned = text.replace("\\n", " ").replace("\\t", " ").replace("\\r", " ").replace("\\\\", " ")
    return [
        f"{path}:{line_no}: смешанный латиница/кириллица в слове: {m.group(0)!r}"
        for m in MIXED_SCRIPT_WORD_RE.finditer(cleaned)
    ]


def check_unclosed_links(text: str, path: Path) -> list[str]:
    issues: list[str] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if UNLINKED_MD_RE.search(line):
            issues.append(f"{path}:{line_no}: незакрытая Markdown-ссылка: {line!r}")
    return issues


def main() -> int:
    issues: list[str] = []
    files = _iter_files()
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            issues.append(f"{path}: не удалось прочитать как UTF-8")
            continue
        except OSError as exc:
            issues.append(f"{path}: ошибка чтения: {exc}")
            continue

        lines = text.splitlines()
        for line_no, line in enumerate(lines, 1):
            issues.extend(check_mojibake(line, path, line_no))
            issues.extend(check_foreign_script(line, path, line_no))
            # Вырезаем только inline-код (`...`), а не всю строку: смешанные
            # слова в обычном тексте строки должны находиться всегда.
            issues.extend(check_mixed_script(strip_inline_code(line), path, line_no))
        issues.extend(check_unclosed_links(text, path))

    if issues:
        print(f"Найдено проблем с гигиеной текста: {len(issues)}")
        for issue in issues:
            print(f"  {issue}")
        return 1

    print(f"Гигиена текста в порядке (проверено файлов: {len(files)}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
