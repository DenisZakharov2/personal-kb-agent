# Second Brain (`personal-kb-agent`)

**Language:** [English](README.en.md) | [Русский](https://github.com/DenisZakharov2/personal-kb-agent/blob/main/README.md)

> Your personal AI assistant that collects useful content from Telegram, YouTube, RSS, articles, email, and local files, structures it in Obsidian, and acts as long-term memory for your AI agents.

[![PyPI version](https://img.shields.io/pypi/v/personal-kb-agent.svg)](https://pypi.org/project/personal-kb-agent/)
[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%20|%203.11%20|%203.12-green.svg)](https://python.org)
[![Obsidian](https://img.shields.io/badge/Obsidian-compatible-blueviolet)](https://obsidian.md)
[![MCP Ready](https://img.shields.io/badge/MCP-ready-orange)](https://modelcontextprotocol.io)

## What it does

`personal-kb-agent` automatically collects materials from your sources (Telegram channels, YouTube, RSS, web pages, email, X/Twitter, local files), creates an AI summary, and saves structured notes to your Obsidian vault. Notes are linked to each other, indexed for search (FTS5 + semantic and hybrid search), and available to any AI agent (Cursor, Claude Code, OpenCode, Hermes, Kimi Claw, etc.) via MCP.

All data is stored **locally on your machine** — as plain Markdown files and SQLite.

## Features

- **7 source types:** Telegram, YouTube, RSS, web pages, email, X/Twitter, local files.
- **Processing pipeline:** collection → relevance gate → LLM summarization → vault write → indexing → catalog and digest.
- **Search and answers:** FTS5, semantic and hybrid search (in-memory vector index), `kb-agent ask` with citations.
- **Knowledge graph and insights:** note links, entities, contradictions, proactive insights, MOC, and digests.
- **Long-term memory:** facts with namespaces, sessions, and TTL, exposed via MCP.
- **MCP server:** 36 tools, MCP Resources and Prompts, human-in-the-loop confirmation model.
- **Web UI:** local interface with Bearer token, CSRF protection, and CSP nonce.
- **Feedback and self-improvement:** note ratings, prompt versions, change proposals.
- **Reliability and DX:** unified heavy-service cache (`RuntimeServices`), unified error contract (`error_code`/`retryable`/`hint`), `AppConfig` subconfigs.

## Quick start

```bash
git clone https://github.com/DenisZakharov2/personal-kb-agent.git
cd personal-kb-agent
pip install -e .
cp .env.example .env
# edit .env: set KB_VAULT_PATH and your LLM key
kb-agent interview init
kb-agent process run
kb-agent ask "What have I learned recently?"
```

### Installation and extras

```bash
pip install -e .                  # base install (includes yt-dlp)
pip install -e ".[semantic]"      # sentence-transformers for semantic search
pip install -e ".[rerank]"        # CrossEncoder for reranking
pip install -e ".[webui]"         # FastAPI + uvicorn for kb-agent webui
pip install -e ".[telegram]"      # Telethon (Telegram fallback collector)
pip install -e ".[otel]"          # OpenTelemetry traces
pip install -e ".[dev]"           # tests, ruff, mypy, pip-audit, etc.
```

### Main `.env` variables

| Variable | Purpose | Example |
|----------|---------|---------|
| `KB_VAULT_PATH` | Path to your Obsidian vault | `/home/user/Documents/KB` |
| `KB_TELEGRAM_CHANNELS` | Telegram channels (comma-separated) | `example_tg_channel` |
| `KB_YOUTUBE_CHANNELS` | YouTube channels (full URLs) | `https://youtube.com/@example` |
| `KB_LLM_PROVIDER` | LLM provider | `openai`, `kimi`, `ollama`, `openrouter` |
| `KB_OPENAI_API_KEY` | Provider API key | `sk-...` |
| `KB_OPENAI_BASE_URL` | Provider API base URL | `https://api.openai.com/v1` |
| `KB_LLM_TIMEOUT` | LLM request timeout, seconds | `60` |
| `KB_LLM_MAX_RETRIES` | Retries on 429/5xx and network errors | `2` |
| `KB_LOCAL_PROCESSING_MODE` | Block sending data to external LLM | `true`/`false` |
| `KB_REDACT_FIELDS` | Fields redacted before sending to LLM | `email,phone,canonical_url` |
| `KB_REDACT_SOURCES` | Sources excluded from LLM processing | `tg_private_chan` |
| `KB_LLM_JUDGE_ENABLED` | Second LLM-judge check for prompt injection | `true`/`false` |
| `KB_DIGEST_ENABLED` | Scheduled digest at the end of `process run` | `true`/`false` |
| `KB_DIGEST_SCHEDULE` | Scheduled digest period | `daily`/`weekly`/`all` |
| `KB_PROACTIVE_INSIGHTS_ENABLED` | Global switch for proactive insights | `true`/`false` |
| `KB_PROACTIVE_NOVELTY_MAX_SIM` | Novelty Gate threshold (0.5–0.99) | `0.85` |
| `KB_TELEGRAM_BOT_TOKEN` / `KB_TELEGRAM_CHAT_ID` | Digest delivery to Telegram | token / chat id |
| `KB_EMAIL_IMAP_HOST` / `USER` / `PASSWORD` | Email source access | `imap.example.com` |
| `KB_WEBUI_TOKEN` | Web UI Bearer token for non-loopback hosts | `...` |

The full list is in `.env.example` and [SECURITY.md](SECURITY.md).

## Main commands

| Task | Command |
|------|---------|
| Collect materials and summarize | `kb-agent process run` |
| Save an article/video by URL | `kb-agent capture "https://..."` |
| Ask a question about your KB | `kb-agent ask "Your question"` |
| Search notes | `kb-agent search "query"` |
| Weekly digest | `kb-agent digest --period weekly` |
| Map of Content (MOC) | `kb-agent moc --all` |
| Anki flashcards | `kb-agent flashcards export` |
| Web interface | `kb-agent webui` |
| Add a source | `kb-agent sources add telegram <channel>` |
| Confirm a pending change | `kb-agent confirm <change_id>` |
| MCP server for AI agents | `kb-agent mcp-serve` |
| Reindex embeddings | `kb-agent reindex-embeddings` |
| Proactive insights | `kb-agent insights config/scan/list/ack` |
| Proactive projects | `kb-agent projects list/add/pause/archive` |
| Obsidian sync | `kb-agent sync [--watch]` |
| Metrics and maintenance | `kb-agent metrics`, `kb-agent doctor`, `kb-agent backup` |
| Self-improvement | `kb-agent self-improve ...` |

### `kb-agent process run` exit codes

| Code | Meaning | When returned |
|------|---------|---------------|
| `0` | Success | All sources collected without errors, queue processed without failures |
| `1` | Collection/processing error | At least one source error or queue processing failure (partial success counts as error) |
| `2` | Critical config error | Failed to load configuration (missing profile, invalid paths, etc.) |

On failure, CLI prints a **Source Collection Errors:** block with `source_id` and error text per source, and a separate **Queue Processing Errors** block when `processing_failed > 0`. JSON mode (`--json`) returns `health` (per-source status) and `summary` (totals).

## Connecting an AI agent (MCP)

Add this to your agent config (for example, `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "kb-agent": {
      "command": "kb-agent",
      "args": ["mcp-serve"]
    }
  }
}
```

### MCP tool permission model (36 tools)

**Read-only (available immediately, 15):** `kb_search`, `kb_get_note`, `kb_get_insights`, `kb_sources_status`, `kb_list_proposals`, `kb_get_proposal`, `kb_recall`, `kb_context_pack`, `kb_semantic_search`, `kb_hybrid_search`, `kb_ask_with_sources`, `kb_get_entity`, `kb_graph_neighbors`, `kb_metrics`, `kb_pull_proactive_insights`.

**Direct write / vault generation (13, rate-limited with privacy checks):** `kb_remember`, `kb_forget`, `kb_summarize_session`, `kb_detect_contradictions`, `kb_digest`, `kb_moc`, `kb_export_graph`, `kb_configure_proactive_insights`, `kb_ack_insight`, `kb_upsert_project_context`, `kb_draft_note`, `kb_ingest_url`, `kb_link_notes`.

**Human-confirmed pending writes (8, applied only via `kb-agent confirm <change_id>`):** `kb_add_source`, `kb_remove_source`, `kb_enable_source`, `kb_update_profile`, `kb_revert_prompt`, `kb_reject_proposal`, `kb_propose_merge`, `kb_append_to_note`.

Read and search tools are available immediately; sensitive changes (sources, profile, prompts, note merges) create a pending request and are applied only after your confirmation via `kb-agent confirm <id>`.

### MCP and CLI error contract

MCP errors return `isError=true` and `structuredContent` with `error_code`, `message`, `retryable`, and `hint` fields (plus the legacy `code` field). CLI `--json` errors contain `error` (legacy text), `error_code`, `message`, `retryable`, and `hint`. `retryable=true` means the request can be safely repeated (for example, `rate_limited`, `internal_error`, `extraction_error`).

## Security and privacy

- **Private by default:** private notes and sources (`is_private`) are excluded from MCP responses, the graph, insights, digests, and MOC unless explicitly allowed.
- **Local mode:** `KB_LOCAL_PROCESSING_MODE=true` allows only local providers (`ollama`, `local`, `custom` with a loopback address); with an external provider the LLM request is not performed.
- **Redaction:** `KB_REDACT_FIELDS` and `KB_REDACT_SOURCES` remove sensitive fields and entire sources from external LLM requests.
- **SSRF protection:** external HTTP requests to user URLs go through `kb_agent/utils/net_security.py` (`validate_public_url`, `safe_fetch_bytes`) with per-redirect validation, private/loopback IP blocking, `trust_env=False`, and verified-IP pinning (DNS rebinding protection).
- **Untrusted content:** note content passed to LLM or MCP is wrapped in `<untrusted_note>...</untrusted_note>` with escaped attributes and neutralized closing tags; `PromptScanner` applies to user data but never to `system` prompts; with LLM-judge enabled a scanner failure blocks the request (fail-closed).
- **Human-in-the-loop:** MCP has no confirm tool; pending changes are applied only by a human via CLI. Confirmation/rejection verifies `payload_hash`, `revision`, and expiration.
- **Web UI:** loopback-only by default, Bearer token `KB_WEBUI_TOKEN` for non-loopback hosts, CSRF double-submit (token via header/body only, never query), security headers with CSP nonce.
- **File paths:** local file reads block symlink escapes outside the root (`is_relative_to`); vault/config writes are atomic (`mkstemp` + `fsync` + `os.replace`).
- **SQLite transactions:** multi-step changes run in `BEGIN IMMEDIATE` with `SAVEPOINT` and thread-safe `RLock`; backups only via `backup()` or after `PRAGMA wal_checkpoint(TRUNCATE)`.
- **CI state:** the `kb-state.enc` artifact is encrypted with `KB_STATE_ENCRYPTION_KEY` (AES-256-CBC + PBKDF2, 7-day retention); without the key, state is not persisted.

See [SECURITY.md](SECURITY.md) and [AGENTS.md](AGENTS.md) for details.

## Architecture

```text
kb_agent/
├── sources/      # collectors: telegram, youtube, rss, local_files, web, email, x
├── processing/   # pipeline/ (base, queue, digest, runner), llm_client/ (transport, policy, judge, summarize), privacy
├── storage/      # state (SQLite WAL + FTS5), repos/, proactive/ (settings, projects, insights), vault, pending, catalog, migrations
├── core/         # embeddings, vector_index, runtime_services, search, memory, digest, insights, proactive_insights/, graph, contradictions
├── agents/mcp/   # MCP server: registry, resources, prompts, tools_*
├── cli/          # Typer CLI (kb-agent ...)
├── webui/        # FastAPI Web UI
└── utils/        # net_security, prompt_security, errors, logger, language, frontmatter, vector_math
```

**Stack:** Python 3.10+, SQLite + FTS5, Pydantic v2, Typer, Rich, httpx, MCP, PyYAML. Optional extras: `semantic`/`rerank` (sentence-transformers), `webui` (FastAPI), `telegram` (Telethon), `otel` (OpenTelemetry).

### How the pipeline works

1. **Collection** — new posts, videos, RSS entries, web pages, emails, and files land in `raw_queue`.
2. **Relevance Gate** — material is checked against your goals and topics from the profile.
3. **Summarization** — LLM produces a structured note (JSON schema `SummaryData`), topic is validated against the profile; long texts are processed map-reduce.
4. **Write** — the note is saved to a thematic vault folder with YAML frontmatter.
5. **Indexing** — FTS5 + chunk embeddings; links by shared tags and automatic merge suggestions (`pending`, applied only via `kb-agent confirm`).
6. **Catalog and digest** — `Catalog.md` and `Дайджест.md` are updated; optional scheduled digest and proactive insights.

### Proactive insights and Web UI

- **5 critical-mass triggers:** `cluster_convergence`, `decision_contradiction`, `blind_spot_risk`, `cross_domain_bridge`, `gap_closure`; thresholds, cooldown, daily/weekly budget, and adaptive calibration from user feedback.
- **Management:** `kb-agent insights config/scan/list/ack`, `kb-agent projects list/add/pause/archive`; MCP tools `kb_configure_proactive_insights`, `kb_pull_proactive_insights`, `kb_ack_insight`, `kb_upsert_project_context`.
- **Web UI:** `kb-agent webui` — pages `/`, `/notes/{id}`, `/pending`, `/insights` and APIs `/api/graph`, `/api/insights`, `/api/pending`, `/api/notes/{id}/feedback`.
- **Obsidian sync:** `kb-agent sync [--watch]` — mtime and SHA-256 comparison, Human-First conflict policy.

## Feedback and self-improvement

```bash
kb-agent feedback rate <note_id> 5 --comment "Great summary"
kb-agent feedback tell "Need more code examples"
kb-agent feedback metrics
kb-agent self-improve                # metrics and proposals
kb-agent self-improve list --json
kb-agent self-improve apply-prompt <proposal_id> "prompt text"
kb-agent self-improve rollback agent_prompt 1
```

Proposals are stored in SQLite (`prompt_proposals`) and follow `proposed → confirmed → applied/rejected/failed`. Applying prompts and configs is validated against `tests/eval_set.json` and requires confirmation; prompt rollbacks also require confirmation.

## Contributing

- Report bugs and suggest features via GitHub Issues.
- Pull Requests are welcome; new sources inherit `BaseSource` from `kb_agent/sources/base.py`.
- Before committing, run the checks from [AGENTS.md](AGENTS.md): `pytest -q --ignore=CodereviewKB`, `ruff check .`, `ruff format --check .`, `python scripts/check_mypy_baseline.py`, `scripts/check_prompts_sync.py`, `scripts/check_mcp_docs_sync.py`, `scripts/check_versions_sync.py`, `scripts/check_text_hygiene.py`.

Changes are tracked in [CHANGELOG.md](CHANGELOG.md).

## License

MIT — see [LICENSE](LICENSE).

## Related projects

- [Obsidian](https://obsidian.md) — note storage (vault)
- [Model Context Protocol (MCP)](https://modelcontextprotocol.io) — standard for AI agent integration
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) — YouTube metadata and subtitle collection

## Support

If this project helped you — give it a star and share with colleagues.

*Built with care for mindful knowledge management.*
