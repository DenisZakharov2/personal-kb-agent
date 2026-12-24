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


class TestP2MigrationSafety:
    """P2-5: обязательный бэкап и атомарные SQL-шаги миграций."""

    @staticmethod
    def _make_previous_version_db(path: Path) -> None:
        import sqlite3

        from kb_agent.storage.migrations import _SCHEMA, SCHEMA_VERSION

        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
        for version, step in _SCHEMA:
            if version >= SCHEMA_VERSION:
                break
            if callable(step):
                step(conn)
            elif isinstance(step, str):
                conn.executescript(step)
            conn.execute("INSERT OR REPLACE INTO schema_version (version) VALUES (?)", (version,))
            conn.commit()
        conn.close()

    def test_backup_failure_aborts_migration(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sqlite3

        from kb_agent.storage import db as db_module
        from kb_agent.storage.migrations import SCHEMA_VERSION, init_schema

        db_path = tmp_path / "old.db"
        self._make_previous_version_db(db_path)
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row

        def _boom(_path: Path) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(db_module, "backup_before_migration", _boom)
        with pytest.raises(RuntimeError):
            init_schema(conn)
        version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        assert version == SCHEMA_VERSION - 1
        conn.close()

    def test_allow_without_backup_flag_proceeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sqlite3

        from kb_agent.storage import db as db_module
        from kb_agent.storage.migrations import SCHEMA_VERSION, init_schema

        db_path = tmp_path / "old.db"
        self._make_previous_version_db(db_path)
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row

        def _boom(_path: Path) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(db_module, "backup_before_migration", _boom)
        assert init_schema(conn, allow_without_backup=True) == SCHEMA_VERSION
        conn.close()

    def test_sql_migration_step_is_atomic_on_failure(self) -> None:
        import sqlite3

        from kb_agent.storage.migrations import _apply_sql_step

        conn = sqlite3.connect(":memory:")
        with pytest.raises(sqlite3.Error):
            _apply_sql_step(conn, "CREATE TABLE atomic_probe (x INTEGER); THIS IS NOT SQL;")
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "atomic_probe" not in tables
        conn.close()
