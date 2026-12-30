# Documented Components

## Core Package (`src/localweave/`)

* **`config/`**: `Settings` (`BaseSettings` resolving `config_dir`, `data_dir`, and `workspace_root` — default cwd, env-overridable via `WORKSPACE_ROOT` — without hardcoded workspace paths) and `EnhancementRulesStore` (mtime-cached `enhancement-rules.json` reader shared by `EnhancementService` and `/clients/*`).
* **`container.py` & `main.py`**: `AppContainer` dataclass and `create_app()` FastAPI factory.
* **`servers/`**: `ServerRegistry`, `Supervisor` (subprocess lifecycle & 10s health loop), `FastMCPBridge` (`StdioTransport`), and `build_mcp_gateway`.
* **`enhancement/`**: `EnhancementService`, `LLMClient`, and `TokenBudget` (4,096-token enhancement input cap).
* **`orchestrator/`**: `OrchestratorAgent` and `IntentCategory` pre-enhancement intent classifier.
* **`openai_compat/`**: `/v1/chat/completions`, `/v1/responses`, `/v1/models`, `/v1/api/version`, `/v1/api-keys/reload`, `ApiKeyManager` bearer auth, and `KeyStore`, which backs the `localweave keys` command (`cli.py`).
* **`memory/`**: `SessionStorage` (SQLite + FTS5 BM25 scoped by `client_id`), `MemoryMCPClient` (in-process `Supervisor` dispatch with HTTP fallback), and `/sessions` router.
* **`tool_registry/`**: `ToolRegistryStorage` for caching and archiving `tools/list` snapshots, plus its own router.
* **`middleware/`**: `OriginGuardMiddleware` (403 for disallowed browser `Origin`s), `BodySizeLimitMiddleware` (413 above `MAX_ENHANCEMENT_BODY_SIZE` on `POST /llm/*`), `RequestTimeoutMiddleware` (60s), `AuditContextMiddleware`, `ActivityLoggingMiddleware`, and the SQLite-backed `PersistentActivityLog`.
* **`pipelines/`**: `DocumentationPipeline`, exposed through `routes/pipelines.py`.
* **`resilience/`**: `CircuitBreaker` and `CircuitBreakerRegistry`.
* **`cache/`**: L1 in-memory LRU + L2 SQLite write-through (`PersistentCache`, `PersistentEnhancementCache`).
* **`routes/`**: `health`, `servers`, `clients`, `mcp_proxy`, `enhancement`, `audit`, `pipelines`.
* **`dashboard/`**: HTMX + Jinja2 observability UI (`templates/`).
* **`security/`**: `audit.py` (structlog JSON), `audit_integrity.py` (SHA256 checksums), `security_alerts.py`, and `keyring_manager.py`.

## Bridge & Standalone Packages

* **`bridge/`**: Node ESM stdio MCP bridge (`localweave-bridge.js`, `bridge-result.js`).
* **`packages/rag/`**: `localweave-rag` (`localweave-rag-mcp` + `ragctl` CLI).
* **`packages/cli-coder-mcp/`**: Read-only local repo & doc-drafting MCP server.
* **`packages/llm-daemon-mcp/`**: Small-text transform & route-classification MCP server.
* **`packages/ornith-harness/`**: Grounded Q&A & stale-doc cleanup CLI harness (`harness.py`) and agent skills (`skills/`).
* **`packages/llama-router/`**: Genericized `llama-server` multi-model presets and launchd `.plist.template` files.
* **`packages/selection-assistant/`**: Genericized macOS SwiftUI `SelectionDaemon` app and launchd `.plist.template`.

## Deployment (macOS launchd, `launchd/`)

* **`launchd/com.localweave.router.plist.template`**: core router service (`com.localweave.router`, auto-start at login + KeepAlive, `WorkingDirectory` at the deploy tree so relative `.env`/`configs` resolve, logs to `~/.local/state/localweave/localweave.log`).
* **`launchd/install.zsh`**: renders `${HOME}` placeholders, installs `/etc/newsyslog.d/com.localweave.conf` when passwordless sudo is available (otherwise prints the one-time sudo command), bootout/bootstraps the service (with bootstrap retry for the slow-shutdown race), and verifies health on the `PORT` from the deploy `.env`.
* **`launchd/newsyslog.conf.template`**: log rotation for the core, llama-router, and hf-link logs (10 MB / 50 MB thresholds, keep 5 gzipped).
* Kickstart: `launchctl kickstart -k gui/$(id -u)/com.localweave.router` (llama-router: `com.localweave.llama-router`, installed by `packages/llama-router/install-links.zsh`).
