#!/usr/bin/env python3
"""Проверяет синхронность версий между pyproject.toml, SKILL.md и CHANGELOG.md."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _extract(path: Path, pattern: str, label: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(pattern, text, re.MULTILINE)
    if not match:
        raise RuntimeError(f"Не найдена версия в {label} ({path})")
    return match.group(1).strip()


def main() -> int:
    pyproject_ver = _extract(ROOT / "pyproject.toml", r'^version\s*=\s*"([^"]+)"', "pyproject.toml")
    skill_ver = _extract(ROOT / "SKILL.md", r'^version:\s*"([^"]+)"', "SKILL.md")
    changelog_ver = _extract(ROOT / "CHANGELOG.md", r"^##\s+\[(\d+\.\d+\.\d+)\]", "CHANGELOG.md")

    versions = {
        "pyproject.toml": pyproject_ver,
        "SKILL.md": skill_ver,
        "CHANGELOG.md": changelog_ver,
    }
    if len(set(versions.values())) != 1:
        print("✗ Рассинхрон версий:", file=sys.stderr)
        for name, ver in versions.items():
            print(f"  - {name}: {ver}", file=sys.stderr)
        return 1

    minor_series = ".".join(pyproject_ver.split(".")[:2]) + ".x"
    doc_checks = [
        (ROOT / "SECURITY.md", rf"\|\s*{re.escape(minor_series)}\s*\|"),
        (ROOT / "docs/architecture.md", rf"\(v{re.escape(minor_series)}\)"),
    ]
    for doc_path, pat in doc_checks:
        if doc_path.exists() and not re.search(pat, doc_path.read_text(encoding="utf-8")):
            print(
                f"✗ Рассинхрон серии версий ({minor_series}) в {doc_path.relative_to(ROOT)}",
                file=sys.stderr,
            )
            return 1

    print(f"✓ Версии синхронны ({pyproject_ver}, серия {minor_series})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
