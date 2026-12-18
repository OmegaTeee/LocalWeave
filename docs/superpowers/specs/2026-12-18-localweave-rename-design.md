# LocalWeave Rename — Design

## Intent
Rename PromptHub to **LocalWeave**, install it under the new `localweave` namespace in the repo `.venv`, assign organized LocalWeave port numbers, then run all diagnostics (core pytest, bridge Node tests, RAG tests).

## Decisions (user-approved)
- **Approach A: full rename.** No compat shim, no brand-only rename.
  - Python package: `src/prompthub/` → `src/localweave/`; all `prompthub` imports → `localweave`.
  - Distributions/scripts: `prompthub` → `localweave` (core), `prompthub-rag` → `localweave-rag`, `prompthub_rag` → `localweave_rag`, console scripts `localweave`, `localweave-rag-mcp`, `ragctl` (name unchanged).
  - Bridge: `bridge/prompthub-bridge.js` → `bridge/localweave-bridge.js`; npm package `prompthub-providers` → `localweave-providers`.
  - Env vars: `PROMPTHUB_*` → `LOCALWEAVE_*`; defaults `~/.prompthub` → `~/.localweave`, `~/.llama-router` references in package docs/env defaults → `~/.localweave/llama-router` where they denote LocalWeave-owned state (launchd labels `com.prompthub.*` → `com.localweave.*`).
  - All docs, tests, configs, templates updated; no `prompthub`/`PromptHub`/`PROMPTHUB` strings remain in tracked files except historical/reference URLs that are not owned names (check each).
- **Ports (loopback):** core router/dashboard/MCP-gateway/`/v1` proxy **9100** (was 9090); local-LLM upstream (`llama-server`/LM Studio) **9180** (was 18080). Stdio components (bridge, RAG MCP, cli-coder, llm-daemon) have no listen ports; their URL defaults repoint to 9100/9180.
- **Breaking change accepted:** old env vars, data dir, client configs, and import paths stop working. This is a clean-room single-commit repo; no migration shim.

## Non-goals
- No behavior/logic changes beyond naming and ports.
- No new tests; existing suites are the diagnostics.
- The 4 stale RAG integration tests (expecting an `app/` layout) stay as-is unless the rename touches them textually; they remain a known failure to report, not fix.
- Untracked `.env` (may hold secrets): only its `PORT`/`LLM_PORT`/`PROMPTHUB_*` key names/values are updated mechanically; contents not read into the record or committed.

## Verification
1. `grep -ri prompthub` over tracked files (excluding `.venv`, `node_modules`, `.git`) returns nothing.
2. Reinstall: uninstall `prompthub`/`prompthub-rag` from `.venv`, `pip install -e ".[dev]" -e packages/rag`, confirm `localweave` console script exists and `import localweave` works.
3. Diagnostics: core `pytest -q` (164 tests), bridge `node --check` + `node --test`, RAG `pytest -q` (42 passed expected, 4 known-stale failures, 1 live skip).
4. Smoke: `localweave` import + `/health` constants reflect 9100/9180 defaults in `.env.example` and `settings.py`.
