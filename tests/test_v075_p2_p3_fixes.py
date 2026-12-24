"""Регрессионные тесты P2/P3 из аудита v0.7.3 (исправления v0.7.5)."""

from __future__ import annotations

import importlib.util
import sys
import threading
import time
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


class TestP3CircuitBreakerLock:
    """P3: счётчики и переключения circuit breaker защищены threading.Lock."""

    def test_concurrent_failures_and_half_open(self, config) -> None:
        from kb_agent.processing.llm_client import LLMClient

        client = LLMClient(config.model_copy(update={"llm_max_circuit_failures": 5}))
        threads = [threading.Thread(target=client._record_failure) for _ in range(50)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert client.circuit_failures == 50
        assert client.circuit_open is True
        client.circuit_opened_at = time.time() - client.circuit_reset_after - 1
        assert client._circuit_remaining(time.time()) is None
        assert client.circuit_open is False
        assert client.circuit_failures == 0


class TestP2SourceRegistryCacheAndExtra:
    """P2-2: кэш SourceRegistry.load() сохраняет непустой реестр и extra в SQLite."""

    def test_load_caches_non_empty_and_supports_force(self, state, config) -> None:
        from kb_agent.sources.base import SourceConfig
        from kb_agent.sources.registry import SourceRegistry

        registry = SourceRegistry(sources_path=config.sources_path, state=state)
        assert registry.add(
            SourceConfig(
                id="tg_cache",
                type="telegram",
                url="https://t.me/s/cachetest",
                enabled=True,
            )
        )
        assert [s.id for s in registry.list()] == ["tg_cache"]

        # Удаляем строку в обход реестра — без force кэш должен остаться.
        conn = state.connect()
        conn.execute("DELETE FROM sources WHERE source_id = ?", ("tg_cache",))
        conn.commit()
        assert registry.load()["tg_cache"].id == "tg_cache"
        assert registry.load(force=True) == {}

    def test_extra_roundtrip_through_sqlite(self, state, config) -> None:
        from kb_agent.sources.base import SourceConfig
        from kb_agent.sources.registry import SourceRegistry

        registry = SourceRegistry(sources_path=config.sources_path, state=state)
        assert registry.add(
            SourceConfig(
                id="local_extra",
                type="local_files",
                url=str(config.data_dir),
                enabled=True,
                extra={"extensions": [".md", ".pdf"]},
            )
        )

        fresh = SourceRegistry(sources_path=config.sources_path, state=state)
        loaded = fresh.get("local_extra")
        assert loaded is not None
        assert loaded.extra == {"extensions": [".md", ".pdf"]}
