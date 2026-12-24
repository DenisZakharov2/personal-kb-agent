"""Тесты подконфигов AppConfig (v0.8.0, P2-1)."""

from __future__ import annotations

from kb_agent.config import (
    AppConfig,
    EmbeddingConfig,
    LLMConfig,
    PrivacyConfig,
    ProactiveConfig,
)


class TestAppConfigSubconfigs:
    """AppConfig группирует настройки в подконфиги с обратной совместимостью."""

    def test_nested_defaults_and_flat_delegates(self) -> None:
        config = AppConfig()
        assert isinstance(config.llm, LLMConfig)
        assert isinstance(config.embedding, EmbeddingConfig)
        assert isinstance(config.proactive, ProactiveConfig)
        assert isinstance(config.privacy, PrivacyConfig)

        assert config.llm.provider == "openai"
        assert config.llm.model == "gpt-4o-mini"
        assert config.llm.timeout == 60.0
        assert config.embedding.provider == "sentence-transformers"
        assert config.embedding.model == "intfloat/multilingual-e5-small"
        assert config.embedding.reranker_enabled is False
        assert config.proactive.enabled is True
        assert config.proactive.novelty_max_sim == 0.85
        assert config.proactive.digest_enabled is False
        assert config.proactive.digest_schedule == "daily"
        assert config.privacy.local_processing_mode is False
        assert config.privacy.redact_fields == ""
        assert config.privacy.llm_judge_enabled is False

        # Плоские делегаты указывают на те же значения.
        assert config.llm_provider == config.llm.provider
        assert config.openai_model == config.llm.model
        assert config.openai_api_key == config.llm.api_key
        assert config.embedding_model == config.embedding.model
        assert config.reranker_model == config.embedding.reranker_model
        assert config.proactive_insights_enabled == config.proactive.enabled
        assert config.digest_schedule == config.proactive.digest_schedule
        assert config.local_processing_mode == config.privacy.local_processing_mode
        assert config.llm_judge_enabled == config.privacy.llm_judge_enabled

    def test_legacy_flat_kwargs_map_to_subconfigs(self) -> None:
        config = AppConfig(
            llm_provider="ollama",
            openai_model="local-model",
            openai_temperature=0.1,
            openai_max_tokens=512,
            llm_timeout=30.0,
            llm_max_retries=4,
            embedding_provider="openai",
            embedding_model="text-embedding-3-small",
            embedding_base_url="https://emb.example/v1",
            embedding_api_key="emb-key",
            reranker_enabled=True,
            reranker_model="custom-reranker",
            proactive_insights_enabled=False,
            proactive_novelty_max_sim=0.9,
            digest_enabled=True,
            digest_schedule="weekly",
            local_processing_mode=True,
            redact_fields="email,phone",
            redact_sources="tg_secret",
            llm_judge_enabled=True,
        )
        assert config.llm.provider == "ollama"
        assert config.llm.model == "local-model"
        assert config.llm.temperature == 0.1
        assert config.llm.max_tokens == 512
        assert config.llm.timeout == 30.0
        assert config.llm.max_retries == 4
        assert config.embedding.provider == "openai"
        assert config.embedding.model == "text-embedding-3-small"
        assert config.embedding.base_url == "https://emb.example/v1"
        assert config.embedding.api_key == "emb-key"
        assert config.embedding.reranker_enabled is True
        assert config.embedding.reranker_model == "custom-reranker"
        assert config.proactive.enabled is False
        assert config.proactive.novelty_max_sim == 0.9
        assert config.proactive.digest_enabled is True
        assert config.proactive.digest_schedule == "weekly"
        assert config.privacy.local_processing_mode is True
        assert config.privacy.redact_fields == "email,phone"
        assert config.privacy.redact_sources == "tg_secret"
        assert config.privacy.llm_judge_enabled is True

    def test_explicit_nested_values_win_over_flat_aliases(self) -> None:
        config = AppConfig(llm={"model": "nested-model"}, openai_model="flat-model")
        assert config.llm.model == "nested-model"
        assert config.openai_model == "nested-model"

    def test_model_copy_supports_flat_updates(self) -> None:
        config = AppConfig(llm_provider="ollama", openai_model="base")
        copied = config.model_copy(
            update={
                "openai_model": "new-model",
                "embedding_model": "new-embed",
                "proactive_insights_enabled": False,
                "llm_judge_enabled": True,
                "redact_fields": "email",
                "llm_max_circuit_failures": 7,
            }
        )
        assert copied.llm.model == "new-model"
        assert copied.openai_model == "new-model"
        assert copied.embedding.model == "new-embed"
        assert copied.proactive.enabled is False
        assert copied.privacy.llm_judge_enabled is True
        assert copied.privacy.redact_fields == "email"
        # Неизвестные dynamic-атрибуты (как раньше) сохраняются.
        assert getattr(copied, "llm_max_circuit_failures", None) == 7
        # Исходный объект не изменён.
        assert config.openai_model == "base"

    def test_model_copy_nested_update(self) -> None:
        config = AppConfig()
        copied = config.model_copy(update={"llm": config.llm.model_copy(update={"model": "x"})})
        assert copied.llm.model == "x"
        assert config.llm.model == "gpt-4o-mini"

    def test_flat_property_setter_updates_nested(self) -> None:
        config = AppConfig()
        config.openai_model = "changed"
        config.local_processing_mode = True
        config.proactive_insights_enabled = False
        assert config.llm.model == "changed"
        assert config.privacy.local_processing_mode is True
        assert config.proactive.enabled is False

    def test_load_config_env_maps_to_nested(self, monkeypatch) -> None:
        monkeypatch.setenv("KB_LLM_PROVIDER", "ollama")
        monkeypatch.setenv("KB_OPENAI_MODEL", "env-model")
        monkeypatch.setenv("KB_EMBEDDING_PROVIDER", "openai")
        monkeypatch.setenv("KB_EMBEDDING_MODEL", "env-embed")
        monkeypatch.setenv("KB_PROACTIVE_INSIGHTS_ENABLED", "false")
        monkeypatch.setenv("KB_PROACTIVE_NOVELTY_MAX_SIM", "0.91")
        monkeypatch.setenv("KB_DIGEST_ENABLED", "true")
        monkeypatch.setenv("KB_DIGEST_SCHEDULE", "weekly")
        monkeypatch.setenv("KB_LOCAL_PROCESSING_MODE", "true")
        monkeypatch.setenv("KB_REDACT_FIELDS", "email")
        monkeypatch.setenv("KB_LLM_JUDGE_ENABLED", "true")
        from kb_agent.config import load_config

        loaded = load_config()
        assert loaded.llm.provider == "ollama"
        assert loaded.llm.model == "env-model"
        assert loaded.embedding.provider == "openai"
        assert loaded.embedding.model == "env-embed"
        assert loaded.proactive.enabled is False
        assert loaded.proactive.novelty_max_sim == 0.91
        assert loaded.proactive.digest_enabled is True
        assert loaded.proactive.digest_schedule == "weekly"
        assert loaded.privacy.local_processing_mode is True
        assert loaded.privacy.redact_fields == "email"
        assert loaded.privacy.llm_judge_enabled is True


class TestProactiveInsightsPackage:
    """Декомпозиция core/proactive_insights.py на пакет (v0.8.0)."""

    def test_package_layout_and_facade_exports(self) -> None:
        from kb_agent.core import proactive_insights
        from kb_agent.core.proactive_insights import (
            ProactiveInsightDraft,
            ProactiveInsightEngine,
            ScanReport,
            TriggerCandidate,
            budget,
            synthesizer,
            triggers,
            types,
        )

        assert proactive_insights.ProactiveInsightEngine is ProactiveInsightEngine
        assert types.ProactiveInsightDraft is ProactiveInsightDraft
        assert types.ScanReport is ScanReport
        assert types.TriggerCandidate is TriggerCandidate
        assert callable(triggers.TriggerContext.evaluate_project)
        assert callable(budget.passes_prefilter)
        assert callable(synthesizer.synthesize)
        assert callable(synthesizer.novelty_check)


class TestProactiveStoragePackage:
    """Декомпозиция storage/proactive.py на пакет (v0.8.0)."""

    def test_package_layout_and_facade_exports(self) -> None:
        from kb_agent.storage import proactive
        from kb_agent.storage.proactive import (
            VALID_PRESETS,
            ProactiveRepository,
            build_project_embedding_text,
            constants,
            effective_cooldown_days,
            insights,
            projects,
            repository,
            settings,
        )

        assert proactive.ProactiveRepository is ProactiveRepository
        assert repository.ProactiveRepository is ProactiveRepository
        assert issubclass(ProactiveRepository, settings.ProactiveSettingsMixin)
        assert issubclass(ProactiveRepository, projects.ProactiveProjectsMixin)
        assert issubclass(ProactiveRepository, insights.ProactiveInsightsMixin)
        assert VALID_PRESETS == constants.VALID_PRESETS
        assert callable(build_project_embedding_text)
        assert callable(effective_cooldown_days)
        for method in ("get_settings", "configure_settings", "upsert_project", "get_insight"):
            assert hasattr(ProactiveRepository, method)


class TestLlmClientPackage:
    """Декомпозиция processing/llm_client.py на пакет (v0.8.0)."""

    def test_package_layout_and_facade_exports(self) -> None:
        import kb_agent.processing.llm_client as llm_mod
        from kb_agent.processing.llm_client import (
            LLMClient,
            LLMResponse,
            SummaryData,
            _extract_json_block,
            _split_for_summarize,
            client,
            judge,
            models,
            ollama,
            policy,
            summarize,
            transport,
        )

        assert llm_mod.LLMClient is LLMClient
        assert client.LLMClient is LLMClient
        assert models.LLMResponse is LLMResponse
        assert models.SummaryData is SummaryData
        assert callable(_extract_json_block)
        assert callable(_split_for_summarize)
        assert callable(ollama._probe_local_ollama_model)
        # Patch-совместимость: tests патчат kb_agent.processing.llm_client.httpx.Client.
        assert llm_mod.httpx is not None
        assert issubclass(LLMClient, judge.LLMJudgeMixin)
        assert issubclass(LLMClient, policy.LLMPolicyMixin)
        assert issubclass(LLMClient, transport.LLMTransportMixin)
        assert issubclass(LLMClient, summarize.LLMSummarizeMixin)
        for method in (
            "complete",
            "complete_stream",
            "summarize",
            "summarize_structured",
            "privacy_policy_error",
            "close",
        ):
            assert hasattr(LLMClient, method)


class TestPipelinePackage:
    """Декомпозиция processing/pipeline.py на пакет (v0.8.0)."""

    def test_package_layout_and_facade_exports(self) -> None:
        from kb_agent.processing import pipeline
        from kb_agent.processing.pipeline import (
            FAILURE_THRESHOLD,
            Pipeline,
            base,
            client,
            digest,
            format_run_digest,
            queue,
            run_digest,
            run_pipeline,
            tg_stats_empty,
            yt_stats_empty,
        )

        assert pipeline.Pipeline is Pipeline
        assert client.Pipeline is Pipeline
        assert issubclass(Pipeline, queue.PipelineQueueMixin)
        assert issubclass(Pipeline, digest.PipelineDigestMixin)
        assert issubclass(Pipeline, base.PipelineBase)
        assert FAILURE_THRESHOLD == 3
        assert callable(run_pipeline)
        assert callable(run_digest)
        assert callable(format_run_digest)
        assert tg_stats_empty()["new"] == 0
        assert yt_stats_empty()["new"] == 0
        # Patch-совместимость: тесты патчат эти символы на пакете-фасаде.
        assert callable(pipeline.run_collection)
        assert callable(pipeline.ensure_prompt_seeded)
        for method in (
            "run",
            "_process_queue",
            "_write_vault_digest",
            "_maybe_build_scheduled_digest",
            "_suggest_merge_pending",
            "_link_related_notes",
            "_embed_note",
            "_load_profile",
            "_make_note_id",
            "close",
        ):
            assert hasattr(Pipeline, method)
