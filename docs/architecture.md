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

## Privacy & Resilience Boundaries

* **PrivacyLevel**: `local_only` (never leaves localhost), `free_ok` (may fall back to OpenRouter free tier), `any`.
* **Circuit Breakers**: Per-server and per-LLM-target 3-state breakers (`CLOSED` -> `OPEN` after 3 failures -> `HALF_OPEN` after 30s).
* **Middleware Stack** (outer to inner): `RequestTimeoutMiddleware` -> `AuditContextMiddleware` -> `ActivityLoggingMiddleware` -> `CORSMiddleware`.
