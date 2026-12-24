"""Регрессионные тесты P2/P3 из аудита v0.7.3 (исправления v0.7.5)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def text_hygiene_script() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "scripts" / "check_text_hygiene.py"
    spec = importlib.util.spec_from_file_location("check_text_hygiene", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class TestP2TextHygiene:
    """P2-6: деванагари и смешанные слова вне inline-кода должны находиться."""

    def test_devanagari_detected(self, text_hygiene_script: ModuleType) -> None:
        issues = text_hygiene_script.check_foreign_script(
            "текст с \u0928\u092e\u0938\u094d\u0924\u0947", Path("x.md"), 1
        )
        assert issues

    def test_inline_code_is_stripped_not_whole_line(self, text_hygiene_script: ModuleType) -> None:
        strip = text_hygiene_script.strip_inline_code

        clean = "Используйте `graf знаний` в коде"
        assert text_hygiene_script.check_mixed_script(strip(clean), Path("x.md"), 1) == []

        dirty = "Используйте `код` и на" + "boarding в тексте"
        assert text_hygiene_script.check_mixed_script(strip(dirty), Path("x.md"), 1)
