# headroom-local

A headroom (`headroom-ai`) proxy on **9170** in
front of the llama.cpp router on **9180**. It compresses large tool results
in agent and code-intelligence traffic before the model reads them, which
cuts prompt tokens and prefill time.

```
OpenCode / agents ──► 9170 headroom ──► 9180 llama.cpp router ──► ornith, qwopus, …
Obsidian, cli-coder, ornith-harness ──────► 9180 (direct)
```

## Which endpoint to use

| Client | Base URL | Why |
| --- | --- | --- |
| OpenCode, local agents | `http://127.0.0.1:9170/v1` | Tool output (JSON, logs, code) compresses well |
| Obsidian (guides, marketing copy) | `http://127.0.0.1:9180/v1` | Prose is never compressed; going direct keeps the text exactly as written |
| cli-coder-mcp, ornith-harness | `http://127.0.0.1:9180` | They read the per-slot `n_ctx` from the router's `/models` to size inputs |

Model names are the router aliases (`ornith`, `qwopus`, …) on both ports.
Headroom doesn't change the context window. Ornith already has 128k tokens
per request (see `packages/llama-router/presets.ini`). It only shrinks what
fills that window.

## Install

headroom stays a uv tool (`uv tool install headroom-ai`). This package only
holds the service definition.

```bash
./packages/headroom-local/install-links.zsh            # render plist, load, wait for /readyz
./packages/headroom-local/install-links.zsh --reload   # after editing run-headroom.zsh
./packages/headroom-local/run-headroom.zsh             # foreground, for debugging
```

| | |
| --- | --- |
| LaunchAgent | `com.localweave.headroom` (RunAtLoad + KeepAlive) |
| Log | `~/.local/state/localweave/headroom.log` |
| Health | `curl http://127.0.0.1:9170/readyz` |
| Tested with | headroom-ai 0.44.0 |

The installer uses `HEADROOM_UPSTREAM_URL` (default `http://127.0.0.1:9180`),
not `LLAMA_ROUTER_URL`, so a stale value in your shell doesn't end up in the
plist. Unlike `headroom install`, it edits no shell start-up files and
writes no keys.

## Flags

Set in `run-headroom.zsh`:

| Flag | Why |
| --- | --- |
| `--mode token` | Compresses the newest tool result. `cache` mode with `--lossless` compressed nothing in testing (`ratio_too_high`) |
| `--disable-kompress-openai` | No ML rewriting of prose; only structured/code compressors run |
| `--code-aware` | Tree-sitter AST compression for code (dependency is bundled in the uv tool) |
| `--no-rate-limit` | The default 60 requests/minute throttles agent loops |
| `--request-timeout-seconds 1800` | A 128k-token prompt at ~480 tokens/s takes over 4 minutes to read; the default of 300s is too short |
| `--no-telemetry --no-subscription-tracking --no-learn` | Local only; no quota polling or traffic learning |

## Measured (M3 Max, Ornith 1.5 9B Q5_K_M)

| Request | 9180 direct | 9170 headroom |
| --- | --- | --- |
| Prose (ornith-harness USER-GUIDE.md, ~2.2k tokens) | 2,164 | 2,164 (untouched; one earlier trial added ~330 tokens) |
| Agent turn, 400-row JSON tool result | 22,489 | 13,842 (**−38%**) |

Ornith still picked out the one failing row in the compressed result.
Compression is deterministic, so a repeated request reuses llama-server's
prompt cache.
