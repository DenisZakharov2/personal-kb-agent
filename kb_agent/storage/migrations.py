"""Схема БД и функции миграции (Трек B1).

Содержит `_SCHEMA` — список кортежей ``(version, step)``, где ``step`` может
быть SQL-строкой (выполняется через ``executescript``) или callable-функцией
миграции (для сложных миграций с транзакциями и проверками).

Также содержит ``SCHEMA_VERSION`` и ``backup_before_migration``.
"""

from __future__ import annotations

import os
import re
import sqlite3

from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.storage.migrations")

# Токен для FTS5: буквы/цифры, допускается дефис внутри слова.
# За счёт этого кавычки, звёздочки и прочие операторы FTS5 в запрос не попадают.
_WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)


def _migrate_feedback_allow_zero(conn: sqlite3.Connection) -> None:
    """Разрешает score = 0 (сообщения обратной связи без оценки).

    Миграция идемпотентна: если таблица уже допускает 0, ничего не делает.
    Выполняется в одной транзакции (BEGIN IMMEDIATE ... COMMIT), поэтому
    падение не оставляет БД в полумигрированном состоянии.
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'feedback'"
    ).fetchone()
    if row and "BETWEEN 0 AND 5" in (row["sql"] or ""):
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DROP TABLE IF EXISTS feedback_v2")

        conn.execute(
            """
            CREATE TABLE feedback_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                note_id TEXT NOT NULL,
                score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 5),
                comment TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        has_old_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'feedback'"
        ).fetchone()
        if has_old_table:
            conn.execute(
                """
                INSERT OR IGNORE INTO feedback_v2 (id, note_id, score, comment, created_at)
                SELECT id, note_id, score, comment, created_at FROM feedback
                """
            )
            conn.execute("DROP TABLE feedback")
        conn.execute("ALTER TABLE feedback_v2 RENAME TO feedback")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Миграция feedback: разрешён score = 0")


def _migrate_v34_embedding_blob_and_note_chunks(conn: sqlite3.Connection) -> None:
    """Добавляет BLOB-эмбеддинги, таблицу note_chunks и кэш эмбеддингов памяти.

    Идемпотентна: повторный запуск не падает, если колонки/таблицы уже существуют.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        # 1. Добавляем embedding_blob в note_embeddings (если ещё нет)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(note_embeddings)").fetchall()}
        if "embedding_blob" not in cols:
            conn.execute("ALTER TABLE note_embeddings ADD COLUMN embedding_blob BLOB")

        # 2. Таблица note_chunks для точного RAG по длинным документам
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS note_chunks (
                chunk_id TEXT PRIMARY KEY,
                note_id TEXT NOT NULL REFERENCES notes(note_id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                text TEXT NOT NULL,
                char_start INTEGER NOT NULL DEFAULT 0,
                char_end INTEGER NOT NULL DEFAULT 0,
                embedding_blob BLOB NOT NULL,
                model TEXT NOT NULL,
                dimension INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_note_chunks_note_id ON note_chunks(note_id)")

        # 3. Кэш эмбеддингов в agent_memories
        mem_cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_memories)").fetchall()}
        if "embedding_blob" not in mem_cols:
            conn.execute("ALTER TABLE agent_memories ADD COLUMN embedding_blob BLOB")
        if "embedding_model" not in mem_cols:
            conn.execute("ALTER TABLE agent_memories ADD COLUMN embedding_model TEXT")

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Миграция v34: embedding_blob, note_chunks, кэш эмбеддингов памяти")


def _migrate_v35_agent_memory_namespaces(conn: sqlite3.Connection) -> None:
    """Добавляет пространства имён и провенанс в agent_memories (Трек C5).

    Колонки:
      - namespace TEXT NOT NULL DEFAULT 'default' — изоляция памяти между агентами.
      - agent_id TEXT — идентификатор агента-источника факта.
      - source_note_ids TEXT — JSON-список note_id, из которых выведен факт.
    Индекс idx_agent_memories_ns ускоряет фильтрацию по namespace.
    Идемпотентна: повторный запуск не падает, если колонки уже существуют.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        mem_cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_memories)").fetchall()}
        if "namespace" not in mem_cols:
            conn.execute(
                "ALTER TABLE agent_memories ADD COLUMN namespace TEXT NOT NULL DEFAULT 'default'"
            )
        if "agent_id" not in mem_cols:
            conn.execute("ALTER TABLE agent_memories ADD COLUMN agent_id TEXT")
        if "source_note_ids" not in mem_cols:
            conn.execute("ALTER TABLE agent_memories ADD COLUMN source_note_ids TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_memories_ns ON agent_memories(namespace)"
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Миграция v35: namespace, agent_id, source_note_ids в agent_memories")


def _migrate_v36_vault_sync_state(conn: sqlite3.Connection) -> None:
    """Таблица vault_sync_state для двусторонней синхронизации с Obsidian (Трек D1).

    Хранит состояние каждого файла vault: относительный путь, note_id,
    mtime_ns, sha256 и время последней синхронизации. Используется
    VaultSynchronizer для инкрементального обхода vault.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS vault_sync_state (
                file_path TEXT PRIMARY KEY,
                note_id TEXT,
                mtime_ns INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                last_synced_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            """
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Миграция v36: таблица vault_sync_state")


def _migrate_v38_pending_and_links(conn: sqlite3.Connection) -> None:
    """Расширяет CHECK в pending_changes (append_note) и note_links (manual/supports/related)."""
    pc_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'pending_changes'"
    ).fetchone()
    pc_sql = str(pc_sql_row["sql"] or "") if pc_sql_row else ""
    if "append_note" not in pc_sql:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DROP TABLE IF EXISTS pending_changes_v38_old")
            conn.execute("ALTER TABLE pending_changes RENAME TO pending_changes_v38_old")
            conn.execute(
                """
                CREATE TABLE pending_changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    change_id TEXT UNIQUE NOT NULL,
                    action TEXT NOT NULL CHECK (action IN (
                        'add_source','remove_source','enable_source',
                        'update_profile','revert_prompt','reject_proposal',
                        'merge_notes','append_note'
                    )),
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    parameters TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
                        'pending','confirmed','applied','rejected','failed','expired'
                    )),
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    confirmed_at TEXT,
                    applied_at TEXT,
                    confirmed_by TEXT,
                    result TEXT,
                    revision INTEGER DEFAULT 0,
                    expires_at TEXT,
                    reject_reason TEXT,
                    content_hash TEXT,
                    diff TEXT,
                    created_by TEXT
                )
                """
            )
            conn.execute(
                """
                INSERT INTO pending_changes (
                    id, change_id, action, entity_type, entity_id, parameters, status,
                    created_at, confirmed_at, applied_at, confirmed_by, result,
                    revision, expires_at, reject_reason, content_hash, diff, created_by
                )
                SELECT
                    id, change_id, action, entity_type, entity_id, parameters, status,
                    created_at, confirmed_at, applied_at, confirmed_by, result,
                    revision, expires_at, reject_reason, content_hash, diff, created_by
                FROM pending_changes_v38_old
                """
            )
            conn.execute("DROP TABLE pending_changes_v38_old")
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    nl_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'note_links'"
    ).fetchone()
    nl_sql = str(nl_sql_row["sql"] or "") if nl_sql_row else ""
    if "'manual'" not in nl_sql or "'supports'" not in nl_sql:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DROP TABLE IF EXISTS note_links_v38_old")
            conn.execute("ALTER TABLE note_links RENAME TO note_links_v38_old")
            conn.execute(
                """
                CREATE TABLE note_links (
                    source_note_id TEXT NOT NULL,
                    target_note_id TEXT NOT NULL,
                    link_type TEXT NOT NULL CHECK (link_type IN (
                        'references','contradicts','updates','extends',
                        'manual','supports','related'
                    )),
                    PRIMARY KEY (source_note_id, target_note_id, link_type)
                )
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO note_links (
                    source_note_id, target_note_id, link_type
                )
                SELECT source_note_id, target_note_id, link_type
                FROM note_links_v38_old
                """
            )
            conn.execute("DROP TABLE note_links_v38_old")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    logger.info("Миграция v38: append_note в pending_changes и новые типы note_links")


def _migrate_v37_entity_aliases(conn: sqlite3.Connection) -> None:
    """Таблица entity_aliases для нормализации сущностей графа (Трек D3).

    Позволяет привязывать разные варианты написания одной сущности
    (OpenAI / Open AI / ОпенАИ) к одному canonical_entity_id.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS entity_aliases (
                alias_norm TEXT PRIMARY KEY,
                canonical_entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            """
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Миграция v37: таблица entity_aliases")


def _migrate_v39_proactive_insights(conn: sqlite3.Connection) -> None:
    """Создаёт таблицы проактивных авто-инсайтов (v0.7.0, схема v39).

    Таблицы:
      - proactive_settings (singleton id=1)
      - project_contexts (включая chosen_approach_json и known_risks_json)
      - proactive_insights
      - proactive_trigger_state

    Выполняется атомарно в BEGIN IMMEDIATE + SAVEPOINT. Идемпотентна.
    """

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("SAVEPOINT sp_v39_proactive")
        default_triggers_json = (
            '["cluster_convergence","decision_contradiction",'
            '"blind_spot_risk","cross_domain_bridge","gap_closure"]'
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS proactive_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                preset TEXT NOT NULL DEFAULT 'balanced'
                    CHECK (preset IN ('off', 'quiet', 'balanced', 'research', 'custom')),
                delivery_channels_json TEXT NOT NULL DEFAULT
                    '["mcp_session_start","digest","webui"]',
                enabled_triggers_json TEXT NOT NULL DEFAULT '{default_triggers_json}',
                default_threshold REAL NOT NULL DEFAULT 0.68
                    CHECK (default_threshold BETWEEN 0.40 AND 0.95),
                max_per_day INTEGER NOT NULL DEFAULT 3
                    CHECK (max_per_day BETWEEN 0 AND 20),
                max_per_project_week INTEGER NOT NULL DEFAULT 2
                    CHECK (max_per_project_week BETWEEN 0 AND 20),
                cooldown_days INTEGER NOT NULL DEFAULT 5
                    CHECK (cooldown_days BETWEEN 1 AND 60),
                window_days INTEGER NOT NULL DEFAULT 14
                    CHECK (window_days BETWEEN 3 AND 90),
                onboarding_completed INTEGER NOT NULL DEFAULT 0
                    CHECK (onboarding_completed IN (0, 1)),
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("INSERT OR IGNORE INTO proactive_settings (id) VALUES (1)")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS project_contexts (
                project_id TEXT PRIMARY KEY,
                slug TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                goal TEXT NOT NULL,
                chosen_approach_json TEXT NOT NULL DEFAULT '[]',
                known_risks_json TEXT NOT NULL DEFAULT '[]',
                open_questions_json TEXT NOT NULL DEFAULT '[]',
                constraints_json TEXT NOT NULL DEFAULT '[]',
                key_entities_json TEXT NOT NULL DEFAULT '[]',
                related_topics_json TEXT NOT NULL DEFAULT '[]',
                embedding_blob BLOB,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'paused', 'archived')),
                priority INTEGER NOT NULL DEFAULT 2
                    CHECK (priority BETWEEN 1 AND 3),
                sensitivity_threshold REAL
                    CHECK (
                        sensitivity_threshold IS NULL
                        OR sensitivity_threshold BETWEEN 0.40 AND 0.95
                    ),
                cooldown_days INTEGER
                    CHECK (
                        cooldown_days IS NULL
                        OR cooldown_days BETWEEN 1 AND 60
                    ),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_project_contexts_status
                ON project_contexts(status, priority)
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS proactive_insights (
                insight_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL
                    REFERENCES project_contexts(project_id) ON DELETE CASCADE,
                trigger_type TEXT NOT NULL CHECK (
                    trigger_type IN (
                        'cluster_convergence',
                        'decision_contradiction',
                        'blind_spot_risk',
                        'cross_domain_bridge',
                        'gap_closure'
                    )
                ),
                severity TEXT NOT NULL DEFAULT 'medium'
                    CHECK (severity IN ('urgent', 'high', 'medium')),
                title TEXT NOT NULL,
                statement TEXT NOT NULL,
                project_impact TEXT NOT NULL,
                recommended_action TEXT NOT NULL DEFAULT '',
                evidence_note_ids_json TEXT NOT NULL,
                evidence_fingerprint TEXT NOT NULL UNIQUE,
                embedding_blob BLOB,
                trigger_score REAL NOT NULL,
                novelty_score REAL NOT NULL,
                utility_score REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'unread' CHECK (
                    status IN (
                        'unread', 'shown', 'useful',
                        'already_known', 'irrelevant', 'snoozed'
                    )
                ),
                snooze_until TEXT,
                shown_count INTEGER NOT NULL DEFAULT 0,
                user_note TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_proactive_insights_queue
                ON proactive_insights(status, severity, utility_score DESC, created_at DESC)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_proactive_insights_project
                ON proactive_insights(project_id, created_at DESC)
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS proactive_trigger_state (
                project_id TEXT NOT NULL
                    REFERENCES project_contexts(project_id) ON DELETE CASCADE,
                trigger_type TEXT NOT NULL CHECK (
                    trigger_type IN (
                        'cluster_convergence',
                        'decision_contradiction',
                        'blind_spot_risk',
                        'cross_domain_bridge',
                        'gap_closure'
                    )
                ),
                last_fired_at TEXT,
                last_scanned_note_at TEXT,
                consecutive_dismissals INTEGER NOT NULL DEFAULT 0,
                effective_min_score REAL NOT NULL DEFAULT 0.68,
                PRIMARY KEY (project_id, trigger_type)
            )
            """
        )
        conn.execute("RELEASE SAVEPOINT sp_v39_proactive")
        conn.commit()
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_v39_proactive")
        conn.rollback()
        raise
    logger.info("Миграция v39: таблицы проактивных авто-инсайтов созданы")


def _migrate_v40_sources_extra(conn: sqlite3.Connection) -> None:
    """Добавляет JSON-колонку extra в таблицу sources (P2-2)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(sources)").fetchall()}
    if "extra" in cols:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("ALTER TABLE sources ADD COLUMN extra TEXT")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Миграция v40: sources.extra добавлена")


_SCHEMA: list[tuple[int, str | object]] = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS raw_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT NOT NULL,
            external_id TEXT NOT NULL,
            canonical_url TEXT,
            title TEXT,
            raw_text TEXT,
            raw_hash TEXT UNIQUE,
            received_at TEXT NOT NULL DEFAULT (datetime('now')),
            state TEXT NOT NULL DEFAULT 'new' CHECK (state IN ('new','processing','processed','skipped','failed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            next_retry_at TEXT,
            skipped_reason TEXT,
            UNIQUE(source_id, external_id)
        );
        """,
    ),
    (
        2,
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
            note_id UNINDEXED,
            title,
            tags,
            topic,
            content
        );
        """,
    ),
    (
        3,
        """
        CREATE TABLE IF NOT EXISTS note_links (
            source_note_id TEXT NOT NULL,
            target_note_id TEXT NOT NULL,
            link_type TEXT NOT NULL CHECK (link_type IN ('references','contradicts','updates','extends')),
            PRIMARY KEY (source_note_id, target_note_id, link_type)
        );
        """,
    ),
    (
        4,
        """
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id TEXT NOT NULL,
            score INTEGER NOT NULL CHECK (score BETWEEN 1 AND 5),
            comment TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        5,
        """
        CREATE TABLE IF NOT EXISTS prompt_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            prompt_name TEXT NOT NULL,
            version INTEGER NOT NULL,
            content TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            approved_by TEXT,
            reverted_from INTEGER
        );
        """,
    ),
    (
        6,
        """
        CREATE TABLE IF NOT EXISTS processed (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE NOT NULL,
            processed_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        7,
        """
        ALTER TABLE raw_queue ADD COLUMN published_at TEXT;
        """,
    ),
    (
        8,
        """
        CREATE TABLE IF NOT EXISTS pending_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            change_id TEXT UNIQUE NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('add_source','remove_source','enable_source','update_profile','revert_prompt','reject_proposal')),
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            parameters TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','confirmed','applied','rejected','failed','expired')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            confirmed_at TEXT,
            applied_at TEXT,
            confirmed_by TEXT,
            result TEXT
        );
        """,
    ),
    (
        9,
        """
        CREATE TABLE IF NOT EXISTS sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT UNIQUE NOT NULL,
            source_type TEXT NOT NULL CHECK (source_type IN ('telegram','youtube')),
            channel TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            added_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        10,
        _migrate_feedback_allow_zero,
    ),
    (
        11,
        """
        ALTER TABLE raw_queue ADD COLUMN processing_started_at TEXT;
        ALTER TABLE raw_queue ADD COLUMN lease_expires_at TEXT;
        """,
    ),
    (
        12,
        """
        CREATE TABLE IF NOT EXISTS notes (
            note_id TEXT PRIMARY KEY,
            title TEXT,
            topic TEXT,
            tags TEXT,
            source_id TEXT,
            external_id TEXT,
            canonical_url TEXT,
            file_path TEXT,
            content_hash TEXT,
            revision INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        13,
        """
        DROP TABLE IF EXISTS pending_changes_old;
        ALTER TABLE pending_changes RENAME TO pending_changes_old;
        CREATE TABLE pending_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            change_id TEXT UNIQUE NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('add_source','remove_source','enable_source','update_profile','revert_prompt','reject_proposal')),
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            parameters TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','confirmed','applied','rejected','failed','expired')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            confirmed_at TEXT,
            applied_at TEXT,
            confirmed_by TEXT,
            result TEXT,
            revision INTEGER DEFAULT 0,
            expires_at TEXT,
            reject_reason TEXT,
            content_hash TEXT
        );
        INSERT INTO pending_changes (id, change_id, action, entity_type, entity_id, parameters, status,
                                     created_at, confirmed_at, applied_at, confirmed_by, result)
        SELECT id, change_id, action, entity_type, entity_id, parameters, status,
               created_at, confirmed_at, applied_at, confirmed_by, result
        FROM pending_changes_old;
        DROP TABLE pending_changes_old;
        """,
    ),
    (
        14,
        """
        CREATE TABLE IF NOT EXISTS prompt_proposals (
            proposal_id TEXT PRIMARY KEY,
            target TEXT NOT NULL CHECK (target IN ('prompt','config','source')),
            target_name TEXT NOT NULL,
            current_version INTEGER,
            proposed_version INTEGER,
            diff TEXT,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'proposed'
                CHECK (status IN ('proposed','confirmed','applied','rejected','failed')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            confirmed_at TEXT,
            applied_at TEXT,
            confirmed_by TEXT,
            test_passed INTEGER NOT NULL DEFAULT 0,
            eval_set_id TEXT
        );
        """,
    ),
    (
        15,
        """
        ALTER TABLE pending_changes ADD COLUMN diff TEXT;
        """,
    ),
    (
        16,
        """
        ALTER TABLE pending_changes ADD COLUMN created_by TEXT;
        """,
    ),
    (
        17,
        """
        ALTER TABLE notes ADD COLUMN is_private INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        18,
        """
        ALTER TABLE sources ADD COLUMN is_private INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        19,
        """
        CREATE TABLE IF NOT EXISTS note_raw_content (
            note_id TEXT PRIMARY KEY,
            raw_content TEXT NOT NULL,
            source_id TEXT,
            external_id TEXT,
            canonical_url TEXT,
            raw_hash TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        20,
        """
        ALTER TABLE notes ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        21,
        """
        ALTER TABLE prompt_history ADD COLUMN prompt_type TEXT NOT NULL DEFAULT 'search';
        """,
    ),
    (
        22,
        """
        CREATE TABLE IF NOT EXISTS generation_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id TEXT,
            operation TEXT NOT NULL CHECK (operation IN ('summarize','answer','insights')),
            model TEXT NOT NULL,
            prompt_name TEXT,
            prompt_version INTEGER,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            latency_ms REAL NOT NULL DEFAULT 0,
            cost_usd REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        23,
        """
        ALTER TABLE raw_queue ADD COLUMN note_id TEXT;
        """,
    ),
    (
        24,
        """
        ALTER TABLE notes ADD COLUMN content TEXT;
        """,
    ),
    (
        25,
        """
        CREATE TABLE IF NOT EXISTS agent_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id TEXT UNIQUE NOT NULL,
            content TEXT NOT NULL,
            tags TEXT DEFAULT '',
            importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
            session_id TEXT,
            source TEXT NOT NULL DEFAULT 'agent',
            ttl_days INTEGER,
            expires_at TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
            memory_id UNINDEXED,
            content,
            tags
        );
        """,
    ),
    (
        26,
        """
        CREATE TABLE IF NOT EXISTS note_embeddings (
            note_id TEXT PRIMARY KEY,
            embedding TEXT NOT NULL,
            model TEXT NOT NULL,
            dimension INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (note_id) REFERENCES notes(note_id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_note_embeddings_model ON note_embeddings(model);
        """,
    ),
    (
        27,
        """
        DROP TABLE IF EXISTS sources_old;
        ALTER TABLE sources RENAME TO sources_old;
        CREATE TABLE sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT UNIQUE NOT NULL,
            source_type TEXT NOT NULL,
            channel TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            added_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            is_private INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO sources (id, source_id, source_type, channel, enabled, added_at, updated_at, is_private)
        SELECT id, source_id, source_type, channel, enabled, added_at, updated_at, is_private
        FROM sources_old;
        DROP TABLE sources_old;
        """,
    ),
    (
        28,
        """
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            type TEXT,
            canonical_name TEXT NOT NULL,
            UNIQUE(name, type)
        );
        CREATE TABLE IF NOT EXISTS note_entities (
            note_id TEXT NOT NULL,
            entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            PRIMARY KEY (note_id, entity_id)
        );
        CREATE INDEX IF NOT EXISTS idx_note_entities_entity ON note_entities(entity_id);
        ALTER TABLE notes ADD COLUMN key_claims TEXT;
        ALTER TABLE notes ADD COLUMN confidence REAL;
        """,
    ),
    (
        29,
        """
        CREATE TABLE IF NOT EXISTS digests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT NOT NULL,
            period_start TEXT,
            period_end TEXT,
            file_path TEXT,
            content_hash TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        30,
        """
        CREATE TABLE IF NOT EXISTS agent_sessions (
            session_id TEXT PRIMARY KEY,
            started_at TEXT NOT NULL DEFAULT (datetime('now')),
            last_seen_at TEXT NOT NULL DEFAULT (datetime('now')),
            message_count INTEGER NOT NULL DEFAULT 0,
            summary TEXT
        );
        """,
    ),
    (
        31,
        """
        DROP TABLE IF EXISTS pending_changes_old;
        ALTER TABLE pending_changes RENAME TO pending_changes_old;
        CREATE TABLE pending_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            change_id TEXT UNIQUE NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('add_source','remove_source','enable_source','update_profile','revert_prompt','reject_proposal','merge_notes')),
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            parameters TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','confirmed','applied','rejected','failed','expired')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            confirmed_at TEXT,
            applied_at TEXT,
            confirmed_by TEXT,
            result TEXT,
            revision INTEGER DEFAULT 0,
            expires_at TEXT,
            reject_reason TEXT,
            content_hash TEXT,
            diff TEXT,
            created_by TEXT
        );
        INSERT INTO pending_changes (id, change_id, action, entity_type, entity_id, parameters, status,
                                     created_at, confirmed_at, applied_at, confirmed_by, result,
                                     revision, expires_at, reject_reason, content_hash, diff, created_by)
        SELECT id, change_id, action, entity_type, entity_id, parameters, status,
               created_at, confirmed_at, applied_at, confirmed_by, result,
               revision, expires_at, reject_reason, content_hash, diff, created_by
        FROM pending_changes_old;
        DROP TABLE pending_changes_old;
        """,
    ),
    (
        32,
        """
        ALTER TABLE agent_sessions ADD COLUMN summarized_count INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        33,
        """
        CREATE INDEX IF NOT EXISTS idx_raw_queue_state_retry
            ON raw_queue(state, next_retry_at, lease_expires_at);
        CREATE INDEX IF NOT EXISTS idx_notes_source_external
            ON notes(source_id, external_id);
        CREATE INDEX IF NOT EXISTS idx_notes_topic_flags
            ON notes(topic, is_archived, is_private);
        CREATE INDEX IF NOT EXISTS idx_note_links_target
            ON note_links(target_note_id);
        CREATE INDEX IF NOT EXISTS idx_feedback_note
            ON feedback(note_id);
        CREATE INDEX IF NOT EXISTS idx_pending_changes_status_expires
            ON pending_changes(status, expires_at);
        CREATE INDEX IF NOT EXISTS idx_prompt_history_name_active
            ON prompt_history(prompt_name, is_active);
        """,
    ),
    (
        34,
        _migrate_v34_embedding_blob_and_note_chunks,
    ),
    (
        35,
        _migrate_v35_agent_memory_namespaces,
    ),
    (
        36,
        _migrate_v36_vault_sync_state,
    ),
    (
        37,
        _migrate_v37_entity_aliases,
    ),
    (
        38,
        _migrate_v38_pending_and_links,
    ),
    (
        39,
        _migrate_v39_proactive_insights,
    ),
    (
        40,
        _migrate_v40_sources_extra,
    ),
]

SCHEMA_VERSION = max(v for v, _ in _SCHEMA)


def _apply_sql_step(conn: sqlite3.Connection, step: str) -> None:
    """Выполняет SQL-шаг миграции атомарно.

    ``executescript`` делает неявный COMMIT до выполнения и может оставить БД
    в полуприменённом состоянии при сбое, поэтому оборачиваем скрипт в явную
    транзакцию ``BEGIN IMMEDIATE ... COMMIT`` с откатом при ошибке.
    """
    try:
        conn.executescript(f"BEGIN IMMEDIATE;\n{step}\nCOMMIT;")
    except Exception:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise


def init_schema(
    conn: sqlite3.Connection,
    *,
    allow_without_backup: bool = False,
) -> int:
    """Применяет все шаги схемы до текущей версии. Возвращает итоговую версию.

    При ошибке создания бэкапа перед миграцией миграция прерывается, если не
    передан ``allow_without_backup=True`` или переменная окружения
    ``KB_ALLOW_MIGRATION_WITHOUT_BACKUP=true``.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY
        );
        """
    )
    conn.commit()
    row = conn.execute(
        "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
    ).fetchone()
    current_version = row["version"] if row else 0
    allow_without_backup = allow_without_backup or os.environ.get(
        "KB_ALLOW_MIGRATION_WITHOUT_BACKUP", ""
    ).strip().lower() in ("1", "true", "yes")
    # Бэкап перед деструктивными миграциями только на существующей БД, которой
    # ещё предстоит мигрировать (0 < current_version < SCHEMA_VERSION). На свежей
    # БД (current_version == 0) бэкап не создаётся; на уже актуальной
    # (current_version == SCHEMA_VERSION) тоже не создаётся, чтобы не плодить
    # .bak.*.db при каждом connect()/init_schema().
    if 0 < current_version < SCHEMA_VERSION:
        from pathlib import Path as _Path

        from kb_agent.storage.db import backup_before_migration

        db_row = conn.execute("PRAGMA database_list").fetchone()
        if db_row and len(db_row) >= 3 and db_row[2]:
            try:
                backup_before_migration(_Path(str(db_row[2])))
            except Exception as exc:
                if not allow_without_backup:
                    logger.error("Не удалось создать бэкап перед миграцией: %s", exc)
                    raise RuntimeError(
                        "Бэкап перед миграцией не создан — миграция прервана"
                    ) from exc
                logger.warning(
                    "Не удалось создать бэкап перед миграцией (разрешено явным флагом): %s",
                    exc,
                )
    for version, step in _SCHEMA:
        if version > current_version:
            if callable(step):
                step(conn)
            elif isinstance(step, str):
                _apply_sql_step(conn, step)
            conn.execute(
                "INSERT OR REPLACE INTO schema_version (version) VALUES (?)",
                (version,),
            )
            conn.commit()
            current_version = version
    return current_version
