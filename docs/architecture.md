# Architecture

LocalWeave is structured as a modular monolith in `src/localweave/` with explicit dependency injection via `AppContainer` (`src/localweave/container.py`).

## Application Lifecycle & Dependency Injection

```text
create_app(settings)
  ├── EnhancementRulesStore(settings.enhancement_rules_config)
  ├── ApiKeyManager(settings.api_keys_config)
  └── AppContainer -> app.state.container
        ├── lifespan startup:
        │     ├── setup_audit_logging(data_dir)
        │     ├── PersistentActivityLog (SQLite)
        │     ├── SessionStorage (SQLite + FTS5)
        │     ├── MemoryMCPClient (in-process Supervisor dispatch)
        │     ├── ToolRegistryStorage (SQLite)
        │     ├── ServerRegistry + Supervisor -> FastMCP gateway (/mcp-direct)
        │     ├── CircuitBreakerRegistry
        │     ├── EnhancementService (L1/L2 cache + local/cloud LLM)
        │     ├── DocumentationPipeline
        │     └── OrchestratorAgent
        └── lifespan shutdown:
              └── gateway_exit -> enhancement_service -> orchestrator_agent -> supervisor
```

All route factories (`create_*_router`) receive getter callables bound to `app.state.container` rather than module-level singletons.

## Dual MCP Transport Surfaces

1. **FastMCP Streamable HTTP Gateway (`/mcp-direct/mcp`)**: Aggregates enabled MCP servers behind a single standard MCP HTTP endpoint (`src/localweave/servers/mcp_gateway.py`).
2. **JSON-RPC Proxy (`/mcp/{server}/{path}`) + Node Stdio Bridge (`bridge/localweave-bridge.js`)**: Provides circuit-breaker-guarded, tool-registry-cached JSON-RPC dispatch for stdio clients, with progressive tool disclosure (`discover_tools`, `load_server_tools`) and `inputSchema` minification.

## Deployment (macOS)

XDG-style layout on the reference machine:

| Concern | Location |
| --- | --- |
| Code + config (deploy clone) | `~/.local/share/localweave` (`configs/`, `.env` at its root; canonical git repo may live elsewhere) |
| Runtime data/state (SQLite DBs, audit log) | `~/.local/state/localweave` (`DATA_DIR`, set as an absolute path in the deploy `.env`; `Settings` falls back to `~/.localweave` and does not expand `~`) |
| RAG index + proposals | `~/.localweave/rag` (independent of `DATA_DIR`; to move it, set `RAG_DATA_DIR` in the `qwenstack-rag` entry of `configs/mcp-servers.json`) |
| Llama runtime staging + logs | `~/.llama-router` (model symlinks, logs; scripts symlinked from `packages/llama-router/`, `presets.ini` rendered from it with `${HOME}` expanded) |
| Core router | launchd `com.localweave.router`, port **9100** (`launchd/install.zsh`) |
| Llama router | launchd `com.localweave.llama-router`, port **9180** (`packages/llama-router/install-links.zsh`) |

Notes:

* The core router's `WorkingDirectory` is the deploy tree, so the relative `.env` file (`Settings` `env_file=".env"`) and `configs/` resolve regardless of where `launchctl` starts it. `Settings.workspace_root` (default: process cwd) is the base for supervisor subprocess cwd and dashboard guide/token-budget paths.
* Log rotation is handled by newsyslog (`/etc/newsyslog.d/com.localweave.conf`, rendered from `launchd/newsyslog.conf.template`): launchd holds the log fd from spawn, so a rotated file keeps receiving writes until the next kickstart/restart reopens the fresh path.
* There is no launchd dependency ordering between the router and llama-router; at boot the router's LLM health may report down briefly until 9180 answers (circuit breakers absorb this).

## Privacy & Resilience Boundaries

* **PrivacyLevel**: `local_only` (never leaves localhost), `free_ok` (may fall back to OpenRouter free tier), `any`.
* **Circuit Breakers**: Per-server and per-LLM-target 3-state breakers (`CLOSED` -> `OPEN` after 3 failures -> `HALF_OPEN` after 30s). Per-server breakers (the `CircuitBreakerRegistry` built by `build_circuit_breaker_registry` in `main.py`) take these from `CB_FAILURE_THRESHOLD` / `CB_RECOVERY_TIMEOUT`. The LLM breakers keep their own hardcoded configs: `llm` and `orchestrator` 3 / 30s, `openrouter` 2 / 60s.
* **Middleware Stack** (outer to inner): `OriginGuardMiddleware` -> `BodySizeLimitMiddleware` -> `RequestTimeoutMiddleware` -> `AuditContextMiddleware` -> `ActivityLoggingMiddleware` -> `CORSMiddleware`.
* **Browser origins**: only the loopback dashboard origins on `PORT` (`http://127.0.0.1`, `localhost`, `[::1]`) plus any in `CORS_ORIGINS` are allowed. `OriginGuardMiddleware` returns 403 for any other `Origin` header, because CORS alone hides responses but still lets simple cross-site POSTs run. Requests without an `Origin` header (CLIs, SDKs, the stdio bridge) are unaffected.
