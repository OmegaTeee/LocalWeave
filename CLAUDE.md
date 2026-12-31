# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.
`AGENTS.md` is a symlink to this file, for Codex and other agents; edit only `CLAUDE.md`.

LocalWeave is a local, privacy-first FastAPI router (port 9100) that manages MCP servers, enhances prompts with a local LLM, and serves an OpenAI-compatible `/v1/` proxy. The core is `src/localweave/`; `packages/` and `bridge/` hold standalone companions.

## Commands

```bash
pip install -e ".[dev]"            # in .venv (Python >= 3.11)
localweave                         # run the router
uvicorn localweave.main:app --reload --port 9100

pytest                             # core tests
pytest tests/unit/test_cache.py    # one file
pytest tests/unit/test_cache.py::TestMemoryCache::test_cache_hit
pytest -k "circuit and breaker"

ruff check src tests
node --test bridge/                # needs no npm install
zsh -n scripts/deploy.zsh          # CI syntax-checks scripts/, launchd/ and packages/*/ .zsh files
```

CI runs ruff and pytest on 3.11 and 3.13, the bridge tests, and the zsh checks. It does not run mypy, which reports many existing errors.

First-time setup also copies `.env.example` to `.env`, and the `configs/*.example.json` files to the same names without `.example`. Those copies are gitignored; change the example file when a config's shape changes.

`packages/rag` is a separate project with its own `pyproject.toml` and heavy dependencies (torch, sentence-transformers). CI skips its tests. `RAG_LIVE=1` enables its live-model tests.

## Architecture

**Wiring.** `create_app()` in `main.py` builds an `AppContainer` (`container.py`). The lifespan fills in its services, so most fields are `None` until startup. Routers come from `create_*_router(...)` factories that take getter callables, not service instances or module singletons. A new service needs a container field, lifespan startup and shutdown, and a getter passed to its router. `main.py` builds `app` at import time, so importing it reads settings and API keys.

**Two ways to reach MCP servers.** Both use the same `ServerRegistry` (config) and `Supervisor` (stdio subprocesses, health loop, restarts):

- `/mcp-direct/mcp`: FastMCP gateway (`servers/mcp_gateway.py`) with tools namespaced by server. It resolves bridges per request, so restarts are transparent; adding or removing a server requires rebuilding it. `GATEWAY_SERVERS` filters what it exposes.
- `POST /mcp/{server}/{path}`: JSON-RPC proxy (`routes/mcp_proxy.py`) with per-server circuit breakers and a cached `tools/list`. The Node stdio bridge (`bridge/localweave-bridge.js`) uses this route and adds progressive tool disclosure and schema minification.

A behavior change to tool dispatch may be needed on both paths.

**Prompt enhancement.** `/llm/enhance` and `/v1/chat/completions` / `/v1/responses` share `EnhancementService`. On `/v1/`, only the last user message is rewritten, and only if the client's API key has `enhance` set. Failures, empty or cut-off replies, and prompts over the token budget pass the original prompt through instead of failing the request. Callers that want a summary rather than a rewrite pass `shorten_long=True`. The `OrchestratorAgent` (intent classification) is reached only through `/llm/orchestrate`; `/v1/` does not use it.

Per-client rules live in `configs/enhancement-rules.json` and merge over `default`. In `model_profiles`, the loader accepts only objects such as `{"coder": {"model": "qwen3-coder"}}` and silently skips plain strings. Use aliases from `packages/llama-router/presets.ini`. A client's own `model_profile` is resolved, but one set on `default` is not, so `default` needs an explicit `model`.

**Privacy.** Each rule has a `privacy_level`: `local_only`, `free_ok` or `any`. The `X-Privacy-Level` header can only make it stricter. OpenRouter fallback must never run for `local_only`.

**Middleware.** Starlette runs the last-added middleware first, so `OriginGuardMiddleware`, added last, is outermost. It returns 403 for unknown browser origins, because CORS alone would still let simple cross-site POSTs run. The enhancement body-size limit covers `/llm/` and deliberately not `/v1/`.

**Client API keys.** `configs/api-keys.json` stores hashes; plain-text keys still work for old files. Error messages must not include file contents or keys. `localweave keys add` and `rotate` print the key once, so the user should run those, not an agent.

## Configuration pitfalls

- `.env` and `configs/` resolve from the current directory. Run `localweave` from the repo root (or the deploy folder).
- `~` is not expanded in `.env` paths; use absolute paths.
- Missing secrets fall back to the OS keyring. Server `env` values in `mcp-servers.json` can also use `{"source": "keyring", "key": "..."}`.
- `CB_*` settings affect only the per-MCP-server circuit breakers. LLM breaker thresholds are hardcoded.

## Deployment

The live router does not run from this checkout. launchd runs a separate clone at `~/.local/share/localweave`, with state in `~/.local/state/localweave`. `scripts/deploy.zsh` (try `--dry-run` first) deploys only what is committed on `main`: it runs the tests, restarts the router, checks `/health`, and rolls back on failure.

| Service | Port |
| --- | --- |
| Core router | 9100 |
| headroom proxy (optional, forwards to 9180) | 9170 |
| llama.cpp router (upstream LLM) | 9180 |

See `docs/architecture.md` and `docs/components.md` for detail. Dated designs and plans are in `docs/superpowers/`. PromptHub is this project's retired predecessor.
