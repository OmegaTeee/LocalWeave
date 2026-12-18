# User Guide — llama-router & daemon stack

## 1. What you built

A loopback-only local LLM stack that bridges the HuggingFace cache to LM Studio and llama.cpp, then to OpenCode and LocalWeave. HF cache GGUF repos are symlinked (never copied) into LM Studio's layout and into a llama-router staging directory, so zero disk is duplicated. A launchd job (`hf-link-models`) resyncs staging symlinks every 15 minutes; a launchd router service (`llama-server --models-preset presets.ini :9180 --models-max 3`) serves the models over an OpenAI-compatible API. No API credentials are handled anywhere in this stack.

| Service | Port | Notes |
|---|---|---|
| llama.cpp router | `http://127.0.0.1:9180` | OpenAI-compatible; `--models-max 3`; loopback only |
| LM Studio / llmster | `:1234` | OpenCode `lmstudio` provider; auth currently off |
| headroom proxy | `:8788` | LM Studio passthrough; `:8787` is the cloud proxy (unused by local paths) |
| LocalWeave daemon | `:9100` | Orchestrator + `daemon` profile → LFM2-8B distill via `:9180` |

## 2. Daily commands

Router control scripts live at `packages/llama-router/{load-model,unload-model,router-status,router-restart}.sh` (runtime symlinks in `~/.llama-router/` and `~/.local/bin`).

| Action | Command |
|---|---|
| Status (loaded first) | `llama-status` |
| Load by alias | `llama-load <alias>` |
| Unload | `llama-unload <alias>` |
| Hard restart | `llama-restart` |
| Reload after INI edit (no restart, loaded models preserved) | `curl 'http://127.0.0.1:9180/models?reload=1'` |
| Backup presets before editing | `cp ~/.llama-router/presets.ini ~/.llama-router/presets.ini.bak` |

Aliases used everywhere (router, OpenCode `llamacpp/<alias>`, LocalWeave profiles, `llama-*` scripts, MCP defaults): `qwopus ornith qwen4 lfm2 lfmtool daemon lfm3`. (Trimmed 2026-12-13: `lfm26`, `nemotron`, and `deepseek` presets and their GGUF repos were removed; `bge-small` stays for LM Studio embeddings.)

zsh shortcuts (dotfiles `30-llama-cpp.zsh`): `lr-status`, `lr-load`, `lr-unload`, `lr-restart`.

Note: already-loaded instances keep their old alias metadata across `?reload=1` — run `llama-restart` after adding aliases to loaded models.

LFM3-1.7B was evaluated as a daemon successor on llama.cpp b13245 (2026-12-13) and failed the A/B gate — empty replies on some extraction inputs, ~14× daemon latency, and empty output under grammar constraints — so `daemon` remains LFM2-1.2B-Tool and `lfm3` is kept only as an alternate. Revisit after a future llama.cpp/model update.

## 3. Using it from OpenCode

OpenCode MCP servers connected: `headroom`, `llm-daemon`, `cli-coder`, `oraios/serena`, `localweave/bridge`.

### llamacpp/* models

List local models:

```bash
opencode --standalone models | grep -E '^(lmstudio|llamacpp)/'
```

Smoke test:

```bash
opencode run -m llamacpp/qwopus "Reply with exactly the word: hi"
```

### llm-daemon tools (server `llm-daemon`)

Tools: `rewrite_text`, `summarize_text`, `extract_fields`, `classify_route`, `daemon_status`. Example asks:

- Rewrite: "Rewrite this paragraph in professional style."
- Summarize: "Summarize the following to 3 sentences."
- Extract: "Extract the keys `author` and `date` from this JSON."
- Route: "Classify this request: coding|search|docs|chat."
- Status: "Is the daemon reachable and loaded?"

### cli-coder tools (server `cli-coder`)

Read-only CLI coder shell MCP server. Local models only summarize output and draft commit messages inside the server — they never generate shell commands. Tools: `git_status`, `git_log`, `grep_text`, `ast_search`, `diff_review`, `code_count`, `summarize_output`, `summarize_file`, `extract_fields_file`, `doc_inventory`, `draft_doc_update`, `draft_commit_message`. Example asks:

- "What's the git status here?"
- "Find lines matching `TODO` in this path."
- "Summarize this file to 3 sentences."
- "Which docs are stale?"

## 4. LocalWeave integration

The LocalWeave daemon runs on `:9100` with its LLM backend at `:9180`. Profiles: orchestrator → `lfm2` (LFM2-8B distill), `coder` → `qwopus`, `instruct` → `ornith`.

Test orchestrate:

```bash
curl -s -X POST localhost:9100/llm/orchestrate -H 'Content-Type: application/json' -d '{"prompt":"fix the bug in the loader","bypass_cache":true}'
```

Connected MCP servers: `headroom`, `llm-daemon`, `cli-coder`, `oraios/serena`, `localweave/bridge`.

LocalWeave backups: deployed `.env.bak-20261209-021020`, `configs/enhancement-rules.json.bak-20261209-021020` (restore + `launchctl kickstart -k gui/$UID/com.localweave.router`).

`cli-coder` is also registered in localweave's MCP fleet (`app/configs/mcp-servers.json`, auto-start) so bridge clients (Claude Code, VS Code) get the same read-only catalog through `localweave-bridge`.

## 5. Keeping documentation current

| Workflow | Tool | Notes |
|---|---|---|
| Stale report | `doc_inventory` | Args: `workdir`, `path`, `max_docs=100`. Returns Markdown docs with size, last-commit date, and stale flag (untouched >30d while code moved). |
| Revision proposal | `draft_doc_update` | Args: `path`, `instruction`, `workdir`. Ornith full-document revision proposal — draft only, never applied. |
| Summarize a file | `summarize_file` | Args: `path`, `workdir`, `max_sentences=3`, `engine="daemon"`. Server reads the file itself; `engine`: `daemon`\|`ornith`; flags `input_truncated`. |

## 6. Troubleshooting

- **Model not found → use aliases.** The router routes/loads by alias; OpenCode model IDs are `llamacpp/<alias>`. Aliases: `qwopus ornith qwen4 lfm2 lfmtool daemon lfm3`. Canonical long preset IDs still work everywhere.
- **Context errors → load LM Studio with an explicit context.** `lms load <model-id> -c 32768 -y --identifier <model-id>` (default context 8192 is too small for OpenCode).
- **Bootstrap I/O race.** `launchctl bootout gui/$UID/com.localweave.llama-router`, wait 3 s, then `launchctl bootstrap gui/$UID ~/Library/LaunchAgents/com.localweave.llama-router.plist`.
- **`hf cache rm` needs the `model/` prefix.** `hf cache rm -y model/<org>/<repo>`; a bare org/repo reports "Nothing to delete".

## Appendix: Phase 2 candidates (not in MVP)

- Approval-gated mutating tier: `git_add`, `git_commit` (confirm param), allowlisted `run_command` with argv validation + denylist.
- Shared helpers with `llm-daemon-mcp` (currently duplicated).
