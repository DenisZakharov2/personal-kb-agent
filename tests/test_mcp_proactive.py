"""Автотесты MCP-контракта и Web UI проактивных авто-инсайтов v0.7.0 (Блок C).

Проверяет:
1. MCP-ресурсы ``kb://insights/unread`` и ``kb://projects/{slug}/insights`` (включая off и privacy).
2. MCP-инструменты ``kb_configure_proactive_insights``, ``kb_upsert_project_context``,
   ``kb_pull_proactive_insights`` (инкремент shown_count и переход в shown после 2 показов),
   ``kb_ack_insight``.
3. Web UI API: ``GET /api/insights/unread``, ``GET/POST /api/insights/settings``,
   ``POST /api/insights/{id}/ack`` — обязательный 403 без валидного CSRF и 200 с валидным CSRF.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from kb_agent.config import AppConfig
from kb_agent.storage.state import StateManager
from kb_agent.webui.app import create_app


def _ensure_mcp_stub() -> None:
    """Минимальная заглушка mcp.types для окружений без установленного пакета mcp."""
    if "mcp" in sys.modules:
        return
    try:
        import mcp.types  # noqa: F401

        return
    except ImportError:
        pass

    mcp_mod = types.ModuleType("mcp")
    types_mod = types.ModuleType("mcp.types")
    server_mod = types.ModuleType("mcp.server")
    models_mod = types.ModuleType("mcp.server.models")

    class _BaseStub:
        def __init__(self, **kwargs: Any) -> None:
            for k, v in kwargs.items():
                setattr(self, k, v)

    stdio_mod = types.ModuleType("mcp.server.stdio")

    class _ServerStub:
        def __init__(self, _name: str = "") -> None:
            pass

        def _dec(self) -> Any:
            return lambda fn: fn

        list_tools = call_tool = list_resources = _dec
        list_resource_templates = read_resource = list_prompts = get_prompt = _dec

    for attr in (
        "Resource",
        "ResourceTemplate",
        "TextContent",
        "CallToolResult",
        "Tool",
        "ToolAnnotations",
        "GetPromptResult",
        "Prompt",
        "PromptArgument",
        "PromptMessage",
        "PromptsCapability",
        "ResourcesCapability",
        "ServerCapabilities",
        "ToolsCapability",
    ):
        setattr(types_mod, attr, _BaseStub)
    server_mod.Server = _ServerStub  # type: ignore[attr-defined]
    models_mod.InitializationOptions = _BaseStub  # type: ignore[attr-defined]
    stdio_mod.stdio_server = lambda: None  # type: ignore[attr-defined]

    sys.modules["mcp"] = mcp_mod
    sys.modules["mcp.types"] = types_mod
    sys.modules["mcp.server"] = server_mod
    sys.modules["mcp.server.models"] = models_mod
    sys.modules["mcp.server.stdio"] = stdio_mod


class _DummyLLM:
    def is_source_excluded(self, _source_id: str | None) -> bool:
        return False


class TestMCPAndWebUIProactive(unittest.TestCase):
    def setUp(self) -> None:
        _ensure_mcp_stub()
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.db_path = self.root / "state.db"
        self.config = AppConfig(
            data_dir=self.root,
            db_path=self.db_path,
            vault_path=self.root / "vault",
            proactive_insights_enabled=True,
        )
        self.state = StateManager(self.db_path)
        self.state.init_db()
        self.llm = _DummyLLM()

    def tearDown(self) -> None:
        self.state.close()
        self._td.cleanup()

    def _seed_insight(self) -> tuple[dict[str, Any], dict[str, Any]]:
        proj = self.state.proactive.upsert_project(
            slug="rag-latency",
            title="Ускорение RAG",
            goal="Снизить p95 до 300ms",
            chosen_approach=["SQLite FTS5", "binary quantization"],
            known_risks=["RAM growth"],
        )
        conn = self.state.connect()
        conn.execute(
            """
            INSERT INTO notes (note_id, title, topic, source_id, content, is_private, is_archived)
            VALUES ('n_101', 'Binary Quantization Pitfalls', 'rag', 'rss_qdrant', 'Details', 0, 0)
            """
        )
        conn.commit()
        ins = self.state.proactive.create_insight_and_update_trigger(
            project_id=proj["project_id"],
            trigger_type="blind_spot_risk",
            severity="high",
            title="Риск деградации recall",
            statement="Бинарная квантизация без rescoring теряет 18% recall.",
            project_impact="Затрагивает выбранный путь поиска.",
            recommended_action="Добавить oversampling 4x.",
            evidence_note_ids=["n_101"],
            evidence_fingerprint="fp_mcp_1",
            embedding_blob=None,
            trigger_score=0.84,
            novelty_score=1.0,
            utility_score=0.86,
        )
        return proj, ins

    def test_mcp_tools_and_resources(self) -> None:
        from kb_agent.agents.mcp import resources, tools_proactive

        env = (self.config, self.state, self.llm)
        orig_tools_env = tools_proactive._get_env
        orig_res_env = resources._get_env
        tools_proactive._get_env = lambda: env  # type: ignore[assignment]
        resources._get_env = lambda: env  # type: ignore[assignment]
        try:
            # 1. kb_configure_proactive_insights
            cfg_res = tools_proactive.kb_configure_proactive_insights_handler(
                None,
                tools_proactive.ConfigureProactiveInsightsInput(
                    preset="quiet",
                    delivery_channels=["mcp_session_start", "webui"],
                    onboarding_completed=True,
                ),
            )
            cfg_data = json.loads(cfg_res[0].text)
            self.assertEqual(cfg_data["preset"], "quiet")
            self.assertTrue(cfg_data["onboarding_completed"])
            self.assertEqual(cfg_data["delivery_channels"], ["mcp_session_start", "webui"])

            # 2. kb_upsert_project_context
            up_res = tools_proactive.kb_upsert_project_context_handler(
                None,
                tools_proactive.UpsertProjectContextInput(
                    slug="rag-latency",
                    title="Ускорение RAG",
                    goal="p95 < 300ms",
                    chosen_approach=["SQLite FTS5", "binary quantization"],
                    known_risks=["RAM growth"],
                ),
            )
            up_data = json.loads(up_res[0].text)
            self.assertEqual(up_data["slug"], "rag-latency")
            self.assertEqual(up_data["chosen_approach"], ["SQLite FTS5", "binary quantization"])
            self.assertEqual(up_data["known_risks"], ["RAM growth"])

            _proj, ins = self._seed_insight()

            # 3. MCP resource kb://insights/unread и kb://projects/{slug}/insights
            unread_raw = asyncio.run(resources.read_resource("kb://insights/unread"))
            unread_data = json.loads(unread_raw)
            self.assertTrue(unread_data["enabled"])
            self.assertEqual(unread_data["unread_count"], 1)
            self.assertIn("<untrusted_note", unread_data["insights"][0]["statement"])

            proj_raw = asyncio.run(resources.read_resource("kb://projects/rag-latency/insights"))
            proj_data = json.loads(proj_raw)
            self.assertEqual(proj_data["project"]["slug"], "rag-latency")
            self.assertEqual(len(proj_data["insights"]), 1)

            # 4. kb_pull_proactive_insights: 2 показа переводят статус в 'shown'
            p1 = json.loads(
                tools_proactive.kb_pull_proactive_insights_handler(
                    None, tools_proactive.PullProactiveInsightsInput(limit=3, mark_shown=True)
                )[0].text
            )
            self.assertEqual(p1["unread_count"], 1)
            self.assertEqual(p1["insights"][0]["shown_count"], 1)

            p2 = json.loads(
                tools_proactive.kb_pull_proactive_insights_handler(
                    None, tools_proactive.PullProactiveInsightsInput(limit=3, mark_shown=True)
                )[0].text
            )
            self.assertEqual(p2["insights"][0]["shown_count"], 2)

            # На 3-й вызов инсайт уже в статусе 'shown' и не возвращается в unread
            p3 = json.loads(
                tools_proactive.kb_pull_proactive_insights_handler(
                    None, tools_proactive.PullProactiveInsightsInput(limit=3, mark_shown=True)
                )[0].text
            )
            self.assertEqual(p3["unread_count"], 0)

            # 5. kb_ack_insight
            ack = json.loads(
                tools_proactive.kb_ack_insight_handler(
                    None,
                    tools_proactive.AckInsightInput(
                        insight_id=ins["insight_id"], status="useful", user_note="Помогло"
                    ),
                )[0].text
            )
            self.assertEqual(ack["insight"]["status"], "useful")

            # 6. При preset='off' ресурс kb://insights/unread возвращает enabled=false
            tools_proactive.kb_configure_proactive_insights_handler(
                None, tools_proactive.ConfigureProactiveInsightsInput(preset="off")
            )
            off_data = json.loads(asyncio.run(resources.read_resource("kb://insights/unread")))
            self.assertFalse(off_data["enabled"])
            self.assertEqual(off_data["unread_count"], 0)
        finally:
            tools_proactive._get_env = orig_tools_env  # type: ignore[assignment]
            resources._get_env = orig_res_env  # type: ignore[assignment]

    def test_webui_endpoints_and_csrf_protection(self) -> None:
        _proj, ins = self._seed_insight()
        app = create_app(config=self.config, state=self.state, allowed_hosts=["testserver"])
        client = TestClient(app)

        # GET /api/insights/unread
        r_unread = client.get("/api/insights/unread")
        self.assertEqual(r_unread.status_code, 200)
        self.assertEqual(r_unread.json()["unread_count"], 1)

        # GET /api/insights/settings
        r_get_set = client.get("/api/insights/settings")
        self.assertEqual(r_get_set.status_code, 200)
        self.assertEqual(r_get_set.json()["preset"], "balanced")

        # POST без CSRF -> 403
        r_ack_403 = client.post(
            f"/api/insights/{ins['insight_id']}/ack",
            json={"status": "useful"},
        )
        self.assertEqual(r_ack_403.status_code, 403)

        r_set_403 = client.post(
            "/api/insights/settings",
            json={"preset": "quiet"},
        )
        self.assertEqual(r_set_403.status_code, 403)

        # POST с валидным double-submit CSRF -> 200
        token = "test-csrf-token-v070"
        client.cookies.set("csrf_token", token)
        headers = {"X-CSRF-Token": token}

        r_set_200 = client.post(
            "/api/insights/settings",
            json={"preset": "quiet", "delivery_channels": ["webui"]},
            headers=headers,
        )
        self.assertEqual(r_set_200.status_code, 200)
        self.assertEqual(r_set_200.json()["preset"], "quiet")

        r_ack_200 = client.post(
            f"/api/insights/{ins['insight_id']}/ack",
            json={"status": "useful"},
            headers=headers,
        )
        self.assertEqual(r_ack_200.status_code, 200)
        self.assertEqual(r_ack_200.json()["insight"]["status"], "useful")

        # HTML страница /insights и бейдж на /
        r_home = client.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn("/insights", r_home.text)
        r_ins_page = client.get("/insights")
        self.assertEqual(r_ins_page.status_code, 200)


if __name__ == "__main__":
    unittest.main()
