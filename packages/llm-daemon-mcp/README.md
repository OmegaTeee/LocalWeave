# llm-daemon-mcp

Tiny stdio MCP server for small-text work (rewrites, summaries, field
extraction, request classification), backed by the resident
LFM2-1.2B-Tool daemon in the local llama.cpp router
(`http://127.0.0.1:9180`, launchd service `com.localweave.llama-router`;
see `../llama-router/README.md`).

## Tools

| Tool | Args | Behavior |
|---|---|---|
| `rewrite_text` | `text`, `style="professional"` | Rewrites in the given style; returns only the new text |
| `summarize_text` | `text`, `max_sentences=3` | Summary only |
| `extract_fields` | `text`, `fields[]` | JSON object with exactly those keys (`{"_unparsed": …}` on model misfire) |
| `classify_route` | `text` | `coding|search|docs|chat`. Keyword rules first; LLM fallback (8B distill, router auto-loads) only when no rule matches |
| `daemon_status` | — | Router reachability + loaded state of daemon/classifier models |

Routing is deliberately rules-first: probe-verified 2026-12-08 that the
1.2B daemon rewrites excellently but does not honor route enums reliably,
while the 8B distill classifier gets them right zero-shot.

## Run / register

Runs on promthub's deployed venv Python (has `fastmcp` + `httpx`):

```bash
python3 \
  packages/llm-daemon-mcp/server.py
```

OpenCode (global):

```bash
opencode mcp add llm-daemon --global \
  --env LLAMA_ROUTER_URL=http://127.0.0.1:9180 \
  -- python3 \
     packages/llm-daemon-mcp/server.py
opencode mcp list   # expect: llm-daemon connected
```

## Env vars

| Var | Default | Purpose |
|---|---|---|
| `LLAMA_ROUTER_URL` | `http://127.0.0.1:9180` | llama.cpp router base URL |
| `LLAMA_DAEMON_MODEL` | `daemon` | Transform model preset alias |
| `LLAMA_CLASSIFIER_MODEL` | `lfm2` | Fallback classifier preset alias |
| `LLAMA_DAEMON_TIMEOUT` | `60` | HTTP timeout, seconds |

The router auto-loads models on first request, so no explicit
load/unload management is needed here (daemon preset has
`load-on-startup = true` in `../llama-router/presets.ini` (runtime symlink at `~/.llama-router/presets.ini`) regardless).
