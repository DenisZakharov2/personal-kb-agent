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


class TestP2EmbeddingsNPlusOneAndHttpReuse:
    """P2-3: один SQL-запрос для notes и переиспользование httpx.Client."""

    def test_semantic_search_chunks_uses_single_notes_query(self, state, config) -> None:
        import struct
        from unittest.mock import MagicMock

        from kb_agent.core.embeddings import EmbeddingEngine, EmbeddingResult

        conn = state.connect()
        for i in range(3):
            nid = f"n{i}"
            conn.execute(
                """
                INSERT INTO notes (note_id, title, topic, tags, is_private, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, datetime('now'), datetime('now'))
                """,
                (nid, f"Title {i}", "Общее", ""),
            )
            blob = struct.pack("2f", 1.0, 0.0)
            conn.execute(
                """
                INSERT INTO note_chunks
                    (chunk_id, note_id, chunk_index, text, embedding_blob, model, dimension)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (f"c{i}", nid, 0, f"text {i}", blob, "m", 2),
            )
        conn.commit()

        captured: list[str] = []
        conn.set_trace_callback(captured.append)
        try:
            engine = EmbeddingEngine(config=config)
            engine.embed = MagicMock(  # type: ignore[method-assign]
                return_value=EmbeddingResult(text="q", embedding=[1.0, 0.0], model="m", dimension=2)
            )
            results = engine.semantic_search_chunks(state, "q", limit=2, min_similarity=0.0)
        finally:
            conn.set_trace_callback(None)

        assert results
        note_selects = [sql for sql in captured if "FROM notes" in sql and "note_id IN" in sql]
        assert len(note_selects) == 1
        assert not any("FROM notes WHERE note_id = ?" in sql for sql in captured)

    def test_llm_client_reuses_http_client(self, config, monkeypatch) -> None:
        from unittest.mock import MagicMock

        import kb_agent.processing.llm_client as llm_mod
        from kb_agent.processing.llm_client import LLMClient

        created: list[object] = []

        class FakeClient:
            def __init__(self, *args: object, **kwargs: object) -> None:
                self.calls = 0
                created.append(self)

            def post(self, *args: object, **kwargs: object) -> MagicMock:
                self.calls += 1
                resp = MagicMock()
                resp.status_code = 200
                resp.json.return_value = {
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {},
                }
                return resp

            def close(self) -> None:
                pass

        monkeypatch.setattr(llm_mod.httpx, "Client", FakeClient)
        client = LLMClient(config)
        r1 = client.complete([{"role": "user", "content": "one"}])
        r2 = client.complete([{"role": "user", "content": "two"}])

        assert r1.text == "ok" and r2.text == "ok"
        assert len(created) == 1
        assert created[0].calls == 2  # type: ignore[attr-defined]
        client.close()

    def test_embedding_engine_reuses_http_client(self, config, monkeypatch) -> None:
        import kb_agent.core.embeddings as emb_mod
        from kb_agent.core.embeddings import EmbeddingEngine

        created: list[object] = []

        class FakeResponse:
            def raise_for_status(self) -> None:
                pass

            def json(self) -> dict:
                return {"data": [{"embedding": [0.1, 0.2]}]}

        class FakeClient:
            def __init__(self, *args: object, **kwargs: object) -> None:
                self.calls = 0
                created.append(self)

            def post(self, *args: object, **kwargs: object) -> FakeResponse:
                self.calls += 1
                return FakeResponse()

            def close(self) -> None:
                pass

        monkeypatch.setattr(emb_mod.httpx, "Client", FakeClient)
        cfg = config.model_copy(
            update={
                "embedding_provider": "openai",
                "embedding_base_url": "https://embeddings.example/v1",
                "embedding_api_key": "k",
            }
        )
        engine = EmbeddingEngine(config=cfg)
        assert engine.embed("one") is not None
        assert engine.embed("two") is not None
        assert len(created) == 1
        assert created[0].calls == 2  # type: ignore[attr-defined]
        engine.close()


class TestP2WebUISafetyAndAsyncOffload:
    """P2-4: WebUI — 400 на битый JSON, CSRF до валидации, экранирование, cookie, offload."""

    @staticmethod
    def _client(config, state):
        import os

        from fastapi.testclient import TestClient

        from kb_agent.webui.app import create_app

        os.environ.setdefault("KB_WEBUI_ALLOWED_HOSTS", "testserver")
        app = create_app(config=config, state=state, allowed_hosts=["testserver"])
        return TestClient(app)

    def test_malformed_json_returns_400(self, config, state) -> None:
        client = self._client(config, state)
        r = client.post(
            "/api/pending/any/approve",
            content=b"{not-json",
            headers={"content-type": "application/json"},
        )
        assert r.status_code == 400

    def test_feedback_checks_csrf_before_score_validation(self, config, state) -> None:
        client = self._client(config, state)
        r = client.post("/api/notes/any/feedback", data={"score": "999"})
        assert r.status_code == 403

    def test_pending_page_quotes_change_id_in_action(self, config, state) -> None:
        conn = state.connect()
        bad_id = "chg'><img src=x onerror=alert(1)>"
        conn.execute(
            """
            INSERT INTO pending_changes
                (change_id, action, entity_type, entity_id, parameters, status, created_at, revision)
            VALUES (?, 'append_note', 'note', 'n1', '{}', 'pending', datetime('now'), 0)
            """,
            (bad_id,),
        )
        conn.commit()

        client = self._client(config, state)
        r = client.get("/pending")
        assert r.status_code == 200
        assert "onerror=alert(1)" not in r.text
        assert "chg%27%3E%3Cimg" in r.text

    def test_insights_csrf_cookie_uses_lax_and_keeps_token(self, config, state) -> None:
        client = self._client(config, state)
        r1 = client.get("/insights")
        assert r1.status_code == 200
        set_cookie = r1.headers.get("set-cookie", "")
        assert "samesite=lax" in set_cookie.lower()
        assert "samesite=strict" not in set_cookie.lower()
        token1 = client.cookies.get("csrf_token")
        assert token1
        r2 = client.get("/insights")
        assert r2.status_code == 200
        assert client.cookies.get("csrf_token") == token1

    def test_async_routes_offload_sync_work_to_thread(self) -> None:
        import inspect

        from kb_agent.webui import routes_api

        for fn in (
            routes_api.api_pending_approve,
            routes_api.api_pending_reject,
            routes_api.api_note_feedback,
            routes_api.api_insights_ack,
            routes_api.api_insights_settings_post,
        ):
            assert "to_thread.run_sync" in inspect.getsource(fn)
