# LocalWeave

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
| llama.cpp Router | 9180 | Owned by the LocalWeave templates in `packages/llama-router` |

### Filesystem Layout

| Purpose | Path |
| --- | --- |
| Code + config | `~/.local/share/localweave` |
| Runtime data/state (`DATA_DIR`) | `~/.local/state/localweave` |
| Llama runtime staging/logs | `~/.llama-router` |

### Launchd Services

| Service | Installer | Notes |
| --- | --- | --- |
| `com.localweave.router` | `launchd/install.zsh` | Auto-starts at login |
| `com.localweave.llama-router` | `packages/llama-router/install-links.zsh` | — |
| `com.localweave.hf-link-models` | `packages/llama-router/install-links.zsh` | — |

### Installation

Install the launchd services and model links from the repository:

```bash
# Core router service (auto-starts at login)
./launchd/install.zsh

# Llama router + Hugging Face model links
./packages/llama-router/install-links.zsh
```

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
