"""Тесты долговременной памяти агента (P1-MEM): StateManager + MCP-инструменты."""

from __future__ import annotations

import asyncio

import kb_agent.agents.mcp_server as mcp_server_mod
from kb_agent.agents.mcp_server import handle_call_tool, handle_list_tools


class TestStateMemoryMethods:
    """Методы agent_memories в StateManager."""

    def test_schema_creates_agent_memories_table(self, state):
        """Миграция v25 создаёт таблицу agent_memories и FTS-проекцию."""
        conn = state.connect()
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE name IN ('agent_memories', 'memories_fts')"
            ).fetchall()
        }
        assert "agent_memories" in tables, "Таблица agent_memories не создана"
        assert "memories_fts" in tables, "FTS-проекция memories_fts не создана"

    def test_add_memory_returns_memory_id(self, state):
        memory_id = state.add_memory(content="Пользователь любит кофе", tags="предпочтения")
        assert isinstance(memory_id, str)
        assert len(memory_id) >= 8

    def test_add_memory_clamps_importance(self, state):
        memory_id = state.add_memory(content="факт", importance=99)
        rows = state.list_memories()
        rec = next(r for r in rows if r["memory_id"] == memory_id)
        assert rec["importance"] == 5

    def test_recall_matches_keywords(self, state):
        state.add_memory(content="Проект KB-base на Python", tags="проект,код")
        state.add_memory(content="Погода в Москве сегодня солнечная", tags="погода")
        found = state.recall_memories("Python KB-base")
        assert len(found) >= 1
        assert any("Python" in m["content"] for m in found)

    def test_recall_matches_by_tags(self, state):
        state.add_memory(content="Абстрактный факт", tags="маркетинг,реклама")
        found = state.recall_memories("маркетинг")
        assert len(found) == 1
        assert found[0]["tags"] == "маркетинг,реклама"

    def test_recall_empty_query_lists_recent(self, state):
        state.add_memory(content="Первый факт", importance=5)
        state.add_memory(content="Второй факт", importance=1)
        found = state.recall_memories("")
        assert len(found) == 2
        # Сортировка по важности: важный первым
        assert found[0]["content"] == "Первый факт"

    def test_recall_respects_session_filter(self, state):
        state.add_memory(content="Факт сессии A", session_id="sess-a")
        state.add_memory(content="Факт сессии B", session_id="sess-b")
        found = state.recall_memories("Факт", session_id="sess-a")
        assert len(found) == 1
        assert found[0]["session_id"] == "sess-a"

    def test_recall_respects_min_importance(self, state):
        state.add_memory(content="Важный факт про тесты", importance=5)
        state.add_memory(content="Мелочь про тесты", importance=1)
        found = state.recall_memories("тесты", min_importance=4)
        assert all(m["importance"] >= 4 for m in found)

    def test_expired_memory_excluded(self, state):
        # ttl_days уже истёк — вставляем вручную с прошлой датой
        conn = state.connect()
        conn.execute(
            """
            INSERT INTO agent_memories (memory_id, content, tags, importance, expires_at)
            VALUES ('expired0000', 'Просроченный факт', '', 3, '2000-01-01T00:00:00+00:00')
            """
        )
        conn.commit()
        found = state.recall_memories("")
        assert all("Просроченный" not in m["content"] for m in found)

    def test_forget_memory(self, state):
        memory_id = state.add_memory(content="Удаляемый факт")
        assert state.forget_memory(memory_id) is True
        assert state.forget_memory(memory_id) is False

    def test_cleanup_expired_memories(self, state):
        conn = state.connect()
        conn.execute(
            """
            INSERT INTO agent_memories (memory_id, content, tags, importance, expires_at)
            VALUES ('old0000000', 'Старое', '', 3, '2000-01-01T00:00:00+00:00')
            """
        )
        conn.commit()
        state.add_memory(content="Свежее", ttl_days=30)
        removed = state.cleanup_expired_memories()
        assert removed == 1
        assert all("Старое" not in m["content"] for m in state.list_memories())

    def test_list_memories_limit(self, state):
        for i in range(5):
            state.add_memory(content=f"Факт {i}")
        rows = state.list_memories(limit=3)
        assert len(rows) == 3

    def test_recall_with_session_id(self, state):
        """Проверяет, что recall корректно фильтрует по session_id и не падает."""
        mid1 = state.add_memory(
            "важный факт про LLM", tags="llm,ai", session_id="sess-1", importance=5
        )
        state.add_memory("другой факт", tags="other", session_id="sess-2", importance=3)

        results = state.recall_memories("факт", session_id="sess-1", limit=10)
        assert len(results) >= 1
        assert any(r["memory_id"] == mid1 for r in results)
        assert all(r["session_id"] == "sess-1" for r in results)

        # Без session_id должны находиться оба
        all_results = state.recall_memories("факт", limit=10)
        assert len(all_results) >= 2


class TestMcpMemoryTools:
    """MCP-инструменты kb_remember / kb_recall / kb_forget."""

    def test_tools_are_listed(self):
        tools = asyncio.run(handle_list_tools())
        names = [t.name for t in tools]
        assert "kb_remember" in names
        assert "kb_recall" in names
        assert "kb_forget" in names

    def test_kb_remember_schema_strict(self):
        tools = asyncio.run(handle_list_tools())
        tool = next(t for t in tools if t.name == "kb_remember")
        schema = tool.inputSchema
        assert schema.get("additionalProperties") is False
        assert "content" in schema["required"]

    def test_remember_and_recall_roundtrip(self, config, state, monkeypatch):
        monkeypatch.setattr(mcp_server_mod, "load_config", lambda: config)

        r1 = asyncio.run(
            handle_call_tool(
                "kb_remember",
                {"content": "Пользователь пишет на Python", "tags": ["код"], "importance": 4},
            )
        )
        assert isinstance(r1, list)
        assert "memory_id" in "".join(t.text for t in r1)

        r2 = asyncio.run(handle_call_tool("kb_recall", {"query": "Python"}))
        assert isinstance(r2, list)
        assert "Пользователь пишет на Python" in "".join(t.text for t in r2)

    def test_kb_remember_requires_content(self, config, state, monkeypatch):
        monkeypatch.setattr(mcp_server_mod, "load_config", lambda: config)
        r = asyncio.run(handle_call_tool("kb_remember", {}))
        assert r.isError is True
        assert r.structuredContent["code"] == "invalid_argument"

    def test_kb_forget_unknown_id(self, config, state, monkeypatch):
        monkeypatch.setattr(mcp_server_mod, "load_config", lambda: config)
        r = asyncio.run(handle_call_tool("kb_forget", {"memory_id": "deadbeef"}))
        assert r.isError is True
        assert r.structuredContent["code"] == "not_found"

    def test_kb_forget_deletes(self, config, state, monkeypatch):
        monkeypatch.setattr(mcp_server_mod, "load_config", lambda: config)
        memory_id = state.add_memory(content="Удалить меня")
        r = asyncio.run(handle_call_tool("kb_forget", {"memory_id": memory_id}))
        assert isinstance(r, list)
        assert "удалён" in "".join(t.text for t in r)
        assert state.forget_memory(memory_id) is False

    def test_kb_recall_includes_structured_json_block(self, config, state, monkeypatch):
        """kb_recall добавляет машинно-читаемый JSON-блок с полями фактов."""
        import json

        monkeypatch.setattr(mcp_server_mod, "load_config", lambda: config)
        memory_id = state.add_memory(
            content="Пользователь пишет на Python", tags="код,python", importance=4
        )
        r = asyncio.run(handle_call_tool("kb_recall", {"query": "Python"}))
        text = "".join(t.text for t in r)
        assert "```json" in text
        payload = json.loads(text.split("```json", 1)[1].split("```", 1)[0])
        assert payload["query"] == "Python"
        assert len(payload["memories"]) == 1
        memory = payload["memories"][0]
        assert memory["memory_id"] == memory_id
        assert memory["content"] == "Пользователь пишет на Python"
        assert memory["tags"] == ["код", "python"]
        assert memory["importance"] == 4

    def test_kb_recall_requires_query(self, config, state, monkeypatch):
        monkeypatch.setattr(mcp_server_mod, "load_config", lambda: config)
        r = asyncio.run(handle_call_tool("kb_recall", {}))
        assert r.isError is True
        assert r.structuredContent["code"] == "invalid_argument"
