# Cheat sheet — HF → LM Studio / llama.cpp → OpenCode

Full guide: `README.md` in this directory. Tuning source of truth: `presets.ini`.

## INI presets (`packages/llama-router/presets.ini`; runtime symlink at `~/.llama-router/presets.ini`)

| Action | Command |
|---|---|
| Reload router after edits (no restart, loaded models preserved) | `curl 'http://127.0.0.1:9180/models?reload=1'` |
| Hard restart router | `llama-restart` |
| Backup presets before editing | `cp ~/.llama-router/presets.ini ~/.llama-router/presets.ini.bak` |
| Current presets | `llama-load` (usage lists them) |
| Daemon (auto-loaded at router start) | `LFM2-1.2B-Tool-GGUF` (`load-on-startup = true`) |
| Short aliases (use everywhere) | `qwopus ornith qwen4 lfm2 lfm26 daemon nemotron deepseek` — OpenCode: `llamacpp/qwopus`, LocalWeave profiles, `llama-load lfm2`, MCP defaults |

Sections are preset IDs = OpenCode model IDs. Globals in `[*]` (`n-gpu-layers=999`, `flash-attn=on`, KV `q8_0`); Qwopus ctx 65536, Ornith 262144 (2 slots × 128k), others 32768, daemon LFMs 16384/8192.

## Load / unload (router)

| Action | Command |
|---|---|
| Load by alias | `llama-load qwopus` · aliases: `qwopus ornith qwen4 lfm2 lfm26 lfmtool nemotron deepseek daemon` |
| Unload | `llama-unload qwopus` |
| Status (loaded first) | `llama-status` |
| Raw API load | `curl -s -X POST localhost:9180/models/load -H 'Content-Type: application/json' -d '{"model":"<preset-id>"}'` |
| Raw API unload | `curl -s -X POST localhost:9180/models/unload -H 'Content-Type: application/json' -d '{"model":"<preset-id>"}'` |
| Daemon text transform | `curl -s localhost:9180/v1/chat/completions -H 'Content-Type: application/json' -d '{"model":"LFM2-1.2B-Tool-GGUF","messages":[…],"max_tokens":200}'` |
| Direct paths | `packages/llama-router/{load-model,unload-model,router-status,router-restart}.sh` (runtime symlinks in `~/.llama-router/`) |
| Test against another port | `LLAMA_ROUTER_URL=http://127.0.0.1:18081 llama-load qwopus` |

## HF linking / auto-sync

| Action | Command |
|---|---|
| Preview | `hf-link-models.py --dry-run` |
| Apply + sync OpenCode + refresh router | `hf-link-models.py --sync-opencode --restart-router` |
| LM Studio links only | `hf-link-models.py --no-llama` |
| Staging contents | `ls ~/.llama-router/models` |
| LM Studio links | `find ~/.lmstudio/models -maxdepth 2 -type l` |
| Log | `tail -f ~/.llama-router/logs/hf-link-models.log` |
| Delete cached repo(s) | `hf cache rm -y model/<org>/<repo> …` (note the `model/` prefix) |

New model flow: download to HF cache → run linker once → add `[Section]` to `presets.ini` (path via staging dir) → linker reloads router + syncs OpenCode.

## launchd services

| Action | Command |
|---|---|
| Router status | `launchctl print gui/$UID/com.localweave.llama-router \| grep -E "state =\|pid ="` |
| Linker status | `launchctl print gui/$UID/com.localweave.hf-link-models` (idle between 15-min runs = normal) |
| Restart router | `llama-restart` |
| Run linker now | `launchctl kickstart -k gui/$UID/com.localweave.hf-link-models` |
| Disable | `launchctl bootout gui/$UID/com.localweave.llama-router` (or `…hf-link-models`) |
| Re-enable | `launchctl bootstrap gui/$UID ~/Library/LaunchAgents/com.localweave.llama-router.plist` |
| Bootstrap I/O error? | bootout, wait 3 s, bootstrap again (known race) |

Definitions: `packages/llama-router/launchd/` (installed to `~/Library/LaunchAgents`) · Script: `packages/llama-router/hf-link-models.py`

## llama.cpp router (:9180, loopback)

| Action | Command |
|---|---|
| Models + statuses | `llama-status` or `curl -s localhost:9180/models` |
| OpenAI list | `curl -s localhost:9180/v1/models` |
| Listening check | `lsof -nP -iTCP:9180 -sTCP:LISTEN` |
| Logs | `tail -f ~/.llama-router/logs/llama-router.log` |

Notes: `/models` has more entries than presets (cached presets from `LLAMA_CACHE` + a `default` pseudo-entry from `[*]`) — OpenCode uses preset IDs only. `--models-max 2` in the plist caps loaded instances (daemon counts as one).

## LM Studio / llmster (:1234 via headroom :8788)

| Action | Command |
|---|---|
| Loaded models | `lms ps` |
| Downloaded models | `lms ls` |
| Server status | `lms server status` |
| Load (OpenCode-safe context) | `lms load <model-id> -c 32768 -y --identifier <model-id>` |
| Unload | `lms unload <identifier>` |
| Direct API | `curl -s http://127.0.0.1:1234/api/v1/models` |
| Via headroom | `curl -s http://127.0.0.1:8788/api/v1/models` |

⚠️ Default context 8192 is too small for OpenCode (~11,765-token base prompt in fontforge). Auth currently **off** on llmster; if re-enabled, direct `:1234` needs a Bearer token (GUI → Server Settings → Manage Tokens).
Headroom: **`:8788` = LM Studio** (OpenCode `lmstudio` provider), **`:8787` = cloud**.

## OpenCode

| Action | Command |
|---|---|
| List local models | `opencode --standalone models \| grep -E '^(lmstudio\|llamacpp)/'` |
| Smoke test | `opencode run -m llamacpp/Qwopus3-5-9B-Coder-Flash-i1-GGUF "Reply with exactly the word: hi"` |
| MCP daemon tools | `rewrite_text`, `summarize_text`, `extract_fields`, `classify_route`, `daemon_status` (server `llm-daemon`, connected in OpenCode) |
| MCP server source | `packages/llm-daemon-mcp/` (FastMCP stdio; re-register: `opencode mcp add llm-daemon --global --env LLAMA_ROUTER_URL=http://127.0.0.1:9180 -- python3 packages/llm-daemon-mcp/server.py`) |
| LocalWeave daemon | Orchestrator + `daemon` profile → LFM2-8B distill preset via `:9180` direct (`LLM_PORT=9180`); `coder`→Qwopus, `instruct`→Ornith. Test: `curl -s -X POST localhost:9100/llm/orchestrate -H 'Content-Type: application/json' -d '{"prompt":"fix the bug in the loader","bypass_cache":true}'` |
| LocalWeave backups | deployed `.env.bak-20261209-021020`, `configs/enhancement-rules.json.bak-20261209-021020` (restore + `launchctl kickstart -k gui/$UID/com.localweave.router`) |
| Config warnings | `grep "normalization diagnostic" ~/.local/share/opencode/log/opencode.log \| tail` |
| Plugin errors | `grep "failed to load plugin" ~/.local/share/opencode/log/opencode.log` |

`providers.llamacpp.models` is linker-synced **from `presets.ini` section names** (backup: `~/.llama-router/opencode.json.bak`).

## Model set (current)

Kept presets: Qwopus i1-Q4_K_M · Ornith Q5_K_M · Qwen3.5-4B-MTP · LFM2-8B distill · Nemotron Bolt · DeepSeek distill · LFM2.5-2.6B · LFM2-1.2B-Tool (daemon).
Removed from HF cache 2026-12-08 (~46.4G freed incl. superseded quants): Inkling-2-Mini, Ornith-MTP (protoLabs), Ornith-uncensored, Qwen3.8-9B-heretic, Phi-4-mini (instruct+reasoning), Qwen3.5-4B-EmperoAI distill, Qwopus IQ3_M file, Ornith Q4_K_M file. Details/rationale in README.

## Key paths

| Path | Purpose |
|---|---|
| `~/.cache/huggingface/hub/` | HF cache source of truth |
| `packages/llama-router/presets.ini` | Router tuning (edit me; runtime symlink in `~/.llama-router/`) |
| `~/.local/bin/hf-link-models.py` | Linker/sync script |
| `~/.llama-router/models/` | Router staging symlinks |
| `~/.lmstudio/models/` | LM Studio layout symlinks |
| `~/.llama-router/logs/` | Service logs |
| `~/.config/opencode/opencode.json` | OpenCode config (+ timestamped `.bak`s beside it) |

## Emergency revert

```bash
cp ~/.config/opencode/opencode.json.pre-headroom-port-20261208-191648.bak ~/.config/opencode/opencode.json
# older: .pre-llamacpp-20261208-191527.bak · .pre-localfix-20261208-190208.bak
launchctl bootout gui/$UID/com.localweave.llama-router
launchctl bootout gui/$UID/com.localweave.hf-link-models
```
