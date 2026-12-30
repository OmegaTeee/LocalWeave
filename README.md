# LocalWeave

[![CI](https://github.com/OmegaTeee/LocalWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/OmegaTeee/LocalWeave/actions/workflows/ci.yml)

A local, privacy-first MCP router, prompt enhancer, OpenAI-compatible `/v1/` proxy, and agent harness suite.

## Quickstart

```bash
# 1. Install core Python package (editable + dev tools)
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 2. Seed local configuration
cp .env.example .env
cp configs/mcp-servers.example.json configs/mcp-servers.json
cp configs/api-keys.example.json configs/api-keys.json

# 3. Install Node stdio bridge dependencies
cd bridge && npm install && cd ..

# 4. Run the router
localweave
# or: uvicorn localweave.main:app --reload --port 9100
```

Verify with:

```bash
curl http://127.0.0.1:9100/health
pytest
```

### Client API keys

Apps need a client key to use `/v1/chat/completions` and `/v1/responses`. The example file starts with no keys. Add one for each app:

```bash
localweave keys list                      # clients and settings, never the keys
localweave keys add my-app --description "My app" | pbcopy
localweave keys rotate my-app | pbcopy    # new key; the old one stops working
localweave keys revoke my-app             # asks first; --yes skips the question
```

`add` and `rotate` print the key once. Only its hash is saved, in `configs/api-keys.json`, so it can't be shown again. Run these two yourself rather than through an AI agent, so the key stays out of its logs. Plain-text keys in older files keep working until you rotate them; `list` marks them `PLAIN`.

Run the command from the folder the router runs in, because `configs/` is found from the current folder. For the deployed router:

```bash
cd ~/.local/share/localweave && .venv/bin/localweave keys list
```

## Component Map

| Component | Path | Purpose |
| --- | --- | --- |
| Core Router | [`src/localweave/`](src/localweave/) | FastAPI router, `AppContainer` DI, MCP lifecycle, enhancement, `/v1/` proxy, memory, dashboard |
| Stdio Bridge | [`bridge/`](bridge/) | Node ESM stdio aggregator with progressive tool disclosure & `inputSchema` minification |
| Local RAG | [`packages/rag/`](packages/rag/) | Qwen3 embedding/reranker + ChromaDB index + diff proposal generator (`localweave-rag`) |
| CLI Coder MCP | [`packages/cli-coder-mcp/`](packages/cli-coder-mcp/) | Read-only repo inspection & doc drafting FastMCP server (`git`, `rtk`, `sg`, `difft`, `scc`) |
| LLM Daemon MCP | [`packages/llm-daemon-mcp/`](packages/llm-daemon-mcp/) | Fast small-text transforms & rules-first intent routing over local `llama-server` |
| Ornith Harness | [`packages/ornith-harness/`](packages/ornith-harness/) | Grounded Q&A & stale-doc cleanup CLI harness + agent skills |
| Llama Router | [`packages/llama-router/`](packages/llama-router/) | Genericized `llama-server` multi-model preset & launchd templates |
| Selection Assistant | [`packages/selection-assistant/`](packages/selection-assistant/) | Genericized macOS SwiftUI text-selection utility templates |

See [docs/architecture.md](docs/architecture.md) and [docs/components.md](docs/components.md) for detailed component documentation.

## Deployment and Operations

LocalWeave runs as a set of local services. On macOS the core router and LLM-related daemons are managed via launchd.

### Network Endpoints

| Service | Port | Notes |
| --- | --- | --- |
| Core Router | 9100 | Default HOST `127.0.0.1` |
| headroom proxy | 9170 | Compresses agent/tool traffic, forwards to 9180; `packages/headroom-local` |
| llama.cpp Router | 9180 | Owned by the LocalWeave templates in `packages/llama-router` |

### Filesystem Layout

| Purpose | Path |
| --- | --- |
| Code + config | `~/.local/share/localweave` |
| Runtime data/state (`DATA_DIR`) | `~/.local/state/localweave` (set via `DATA_DIR` in the deploy `.env`; the code default is `~/.localweave`) |
| Llama runtime staging/logs | `~/.llama-router` |

### Launchd Services

| Service | Installer | Notes |
| --- | --- | --- |
| `com.localweave.router` | `launchd/install.zsh` | Auto-starts at login, KeepAlive; installer loads it and waits for `/health` |
| `com.localweave.llama-router` | `packages/llama-router/install-links.zsh` | `llama-server` on 9180, RunAtLoad + KeepAlive; installer loads it and waits for `/v1/models` |
| `com.localweave.hf-link-models` | `packages/llama-router/install-links.zsh` | Runs at load and every 15 min (`StartInterval` 900); installer loads it |
| `com.localweave.headroom` | `packages/headroom-local/install-links.zsh` | headroom proxy on 9170 (RunAtLoad + KeepAlive); installer loads it and waits for `/readyz` |

### Installation

Install the launchd services and model links from the repository:

```bash
# Core router service (auto-starts at login)
./launchd/install.zsh

# Llama router + Hugging Face model links: renders plists, links scripts,
# loads both services, waits for llama-router on 9180
./packages/llama-router/install-links.zsh

# Optional: headroom proxy on 9170 for agent/code traffic (needs the
# headroom-ai uv tool); see packages/headroom-local/README.md
./packages/headroom-local/install-links.zsh
```

Set `LLAMA_SERVER_BIN` before running `install-links.zsh` if `llama-server` is not at `~/llama.cpp/build/bin/llama-server`. Re-running it is safe: a service is reloaded only if it isn't loaded or its plist (or, for llama-router, `presets.ini`) changed, so loaded models aren't dropped. Use `--reload` to force a reload, or `--no-load` to only render and link.

### Continuous integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every push to `main` and on pull requests:

* `ruff check src tests` and `pytest` on Python 3.11 and 3.13
* `node --test bridge/`
* `zsh -n` syntax checks for `scripts/`, `launchd/`, and `packages/*/` installers

The `packages/rag` tests are not run in CI, because they need torch and sentence-transformers.

### Deploying changes

The launchd router runs from the deploy clone (`~/.local/share/localweave`), whose `origin` is this repo. After committing on `main`:

```bash
scripts/deploy.zsh --dry-run   # show pending commits and what would happen
scripts/deploy.zsh             # fast-forward, test, restart, wait for /health
```

The script fast-forwards the deploy clone and reinstalls only if `pyproject.toml` or `bridge/package-lock.json` changed. It runs the test suite, then kickstarts the router, or re-runs `launchd/install.zsh` if the plist template changed. It waits for a new process to answer `/health`. If tests or the health check fail, it rolls back with `git reset --keep`, which preserves local config edits in the deploy clone, and restarts on the old commit only if a restart already happened. Each run appends `<time> <old> <new> <status>` to `~/.local/state/localweave/deploy-history.log`. Uncommitted work is never deployed. Flags: `--skip-tests`, `--force` (restart even when up to date).

### Operations

- **Auto-start:** `com.localweave.router` starts automatically at login.
- **Kickstart:** If a service needs to be restarted manually, kickstart it with:

  ```bash
  launchctl kickstart -k gui/$(id -u)/com.localweave.router
  launchctl kickstart -k gui/$(id -u)/com.localweave.llama-router
  ```

- **Log rotation:** Managed via `/etc/newsyslog.d/com.localweave.conf`, rendered by `install.zsh`.

### Note on PromptHub

PromptHub is retired and replaced by LocalWeave.
