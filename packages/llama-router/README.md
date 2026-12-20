# Local LLM stack: HF cache → LM Studio / llama.cpp → OpenCode

Setup date: 2026-12-08. Machines/services are all loopback-only; no API
credentials are handled by anything described here. See `CHEAT-SHEET.md`
for commands.

## Architecture

```
~/.cache/huggingface/hub            (GGUF repos, snapshots/<hash>/)
        │
        ▼  hf-link-models.py  (launchd, every 15 min)
        ├─► ~/.lmstudio/models/<org>/<repo> ──► snapshot dir
        │     LM Studio / llmster (:1234) ──► headroom :8788 (local-lmstudio)
        │     ──► OpenCode provider `lmstudio`
        │
        └─► ~/.llama-router/models/<repo> ──► snapshot dir   (staging symlinks)
              referenced by absolute path from presets.ini
              llama-server router (:9180, --models-preset) ──► OpenCode provider `llamacpp`
```

Headroom `:8787` is the separate cloud-services proxy, unused by either
local path. Symlinks mean zero duplicated disk usage.

## Component inventory

Canonical sources live in this directory (repo); `~/.llama-router/` holds only runtime state (staging symlinks, logs, backups) plus compatibility symlinks to the files here. Run `install-links.zsh` to (re)create them and load the launchd services (safe to re-run: unchanged services are left running; `--reload` forces, `--no-load` skips). Start with `USER-GUIDE.md` in this directory for the operator-facing walkthrough of daily commands, OpenCode usage, and the doc-maintenance workflow.

| Path | What it is |
|---|---|
| `packages/llama-router/presets.ini` | **Load-tuning source of truth** for the router (canonical; `~/.llama-router/presets.ini` symlinks here) |
| `packages/llama-router/hf-link-models.py` | Idempotent linker/sync script (stdlib-only; `~/.local/bin` symlinks here) |
| `packages/llama-router/launchd/com.localweave.hf-link-models.plist` | Linker every 900 s + at login (installed to `~/Library/LaunchAgents`) |
| `packages/llama-router/launchd/com.localweave.llama-router.plist` | Router service: `llama-server --models-preset presets.ini :9180 --models-max 3`, KeepAlive (installed to `~/Library/LaunchAgents`) |
| `packages/llama-router/{load-model,unload-model,router-status,router-restart}.sh` | Router control scripts (canonical; `~/.local/bin` and `~/.llama-router/` symlinks point here) |
| `packages/llama-router/model-aliases.inc` | Short-name → preset-ID mapping sourced by the scripts |
| `~/.llama-router/models/` | Router staging symlinks referenced by `presets.ini` |
| `~/.lmstudio/models/<org>/<repo>` | Symlinks into LM Studio's expected layout |
| `~/.llama-router/logs/` | `llama-router.log`, `hf-link-models.log` |
| `~/.llama-router/opencode.json.bak` | Rolling backup written by the linker before it edits OpenCode config |
| `~/.config/opencode/opencode.json` | OpenCode config (`lmstudio` + `llamacpp` providers) |
| `~/llama.cpp/build/bin/llama-server` | llama.cpp binary (pre-existing, not managed here) |

## INI presets (load tuning)

Sections are named by preset ID (router API + OpenCode model IDs). Keys are
`llama-server` flags without dashes; `[*]` sets globals, per-model keys
override, launchd CLI args outrank both.

Current tuning: `n-gpu-layers = 999`, `flash-attn = on`,
`cache-type-k/v = q8_0` globally; ctx 65536 for Qwopus; Ornith `c = 262144`
with `parallel = 2` (128k per request — its hybrid attention keeps KV at
~17 KB/token, ~4.4G total, so both primaries still fit on a 36GB M3 Max);
32768 for other coding models, 16384/8192 for the small LFMs.
Verified: `spec-type = draft-mtp` (Qwen3.5-4B-MTP) and `draft-dflash` +
`model-draft` (Nemotron; two "memory fitting" warnings during load are
normal) both initialize and serve.

Notes:

- Each section has an `alias =` short name (`qwopus`, `ornith`, `qwen4`,
  `lfm2`, `lfm26`, `daemon`, `nemotron`, `deepseek`). The router routes and
  loads by alias; OpenCode model IDs (`llamacpp/qwopus`, …), LocalWeave
  profiles, the `llama-*` scripts, and the MCP daemon all use aliases.
  Canonical long IDs still work everywhere. Note: already-loaded instances
  keep their old alias metadata across `?reload=1` — restart the router
  (`llama-restart`) after adding aliases to loaded models.
- The `[*]` section also appears in `/models` as a pseudo-model named
  `default`. Harmless; never select it.
- Editing `presets.ini` takes effect without killing loaded models:
  `curl 'http://127.0.0.1:9180/models?reload=1'` (the linker does this
  automatically on INI-hash or staging changes). A changed/removed preset
  gets unloaded; unchanged loaded models keep running.
- Back up `presets.ini` yourself before major edits (`presets.ini.bak`).

## Model picks

GGUF metadata was read from the files; quant upgrades (2026-12-08) were
probe-verified on fixed code + tool-format tasks before deleting superseded
files. All chat picks carry a chat template and ≥128k trained context.

**Kept (in `presets.ini`, 8):**

| Model | Role | Quant / size / ctx |
|---|---|---|
| Qwopus3.5-9B-Coder-Flash | Primary coding | i1-Q4_K_M, 5.78G, 65536 |
| Ornith-1.5-9B (official) | Primary general/multimodal | Q5_K_M, 6.64G +mmproj, 262144 (2×128k slots) |
| Qwen3.5-4B-MTP | Fast small Qwen, MTP spec | Q4_K_XL, 2.99G, 32768 |
| LFM2-8B-A1B distill (Quantum) | Fast MoE alternate | IQ4_XS, 4.48G, 32768 |
| NVIDIA Nemotron-3.5-Bolt-E4B | Diverse arch, multimodal/audio, dflash draft | Q5_K_XL, 5.83G +draft/mmproj, 32768 |
| DeepSeek-V4-Pro-Qwen3.5-9B distill (heretic) | Alternate lineage, multimodal | IQ4_XS, 5.36G +mmproj, 32768 |
| LFM2.5-2.6B-GGUF | Non-resident alternate (reasoning token burn — poor for low-latency transforms) | Q4_K_M, 1.67G, 16384 |
| LFM2-1.2B-Tool-GGUF | **Daemon (resident)**: instant rewrites/summaries/extraction | Q4_K_M, 0.73G, 8192, `load-on-startup` |

There is **no 4B LFM2**: LiquidAI's lineup is 230M/350M/700M/1.2B/2.6B/
8B-A1B/24B-A2B plus Tool/Extract/RAG specialists. The 2.6B dense and 1.2B
Tool above are the closest daemon candidates; the 1.2B-Tool won on probe
(instant, best rewrites; enum routing unreliable — see Daemon workflow).

**Removed from HF cache (executed 2026-12-08, ~46.4G freed):**

| Removed | Size freed |
|---|---|
| `unsloth/Inkling-2-Mini-GGUF` (whole repo) | 12.80G |
| `protoLabsAI/Ornith-1.5-9B-MTP-GGUF` (whole repo) | 6.37G |
| `mradermacher/Ornith-1.5-9B-uncensored-i1-GGUF` (whole repo) | 4.37G |
| `mradermacher/Qwen3.8-9B-heretic-uncensored-i1-GGUF` (whole repo) | 4.37G |
| `unsloth/Phi-4-mini-instruct-GGUF` (whole repo, preset removed) | 2.85G |
| `unsloth/Phi-4-mini-reasoning-GGUF` (whole repo) | 2.78G |
| `mradermacher/Qwen3.5-4B-EmperoAI-…Distill-Heretic…` (whole repo) | 2.53G |
| Superseded files: Qwopus `i1-IQ3_M`, Ornith `Q4_K_M` (blobs refcount-checked) | 10.30G |

`unsloth/bge-small-en-v1.5-GGUF` (0.07G) was kept: embedding model for
LM Studio, excluded from chat presets only. Note: `hf cache rm` needs the
`model/` prefix (`hf cache rm -y model/<org>/<repo>`; bare org/repo reports
"Nothing to delete").

## How auto-discovery works

1. The linker scans `~/.cache/huggingface/hub/models--<org>--<repo>` dirs,
   resolves the snapshot via `refs/main` (fallback: newest snapshot dir),
   and requires at least one non-`mmproj` `.gguf`. Whole snapshot dirs are
   linked, so `mmproj-*` companions travel with the model. LM Studio picks
   links up live (`lms ls`).
2. The router is **preset-driven**: a new HF download joins OpenCode's
   `llamacpp` provider only after a section is added to `presets.ini`
   (path via the staging symlink dir). The linker notices INI changes by
   hash and refreshes the router via `?reload=1` (restart fallback), and
   syncs `providers.llamacpp.models` from the INI section names.
3. Dangling symlinks pointing into the HF hub are pruned. Real files/dirs
   are never touched. `presets.ini` advances by hand only.

## Daily workflows

### Add a new HF model

Download into the HF cache as usual → run the linker once (links staging +
LM Studio) → add a `[Section]` to `presets.ini` pointing at
`~/.llama-router/models/<Repo>/<file>.gguf` → the linker reloads the router
and syncs OpenCode within 15 min (or run it manually).

### Use models via LM Studio (`lmstudio/…`)

OpenCode → headroom `:8788` → llmster `:1234`. Auth on llmster is currently
**off**; the headroom path is kept as the intended route.

⚠️ **Context length:** llmster's default loaded context is 8192 tokens;
OpenCode's base prompt in fontforge is ~11,765 tokens, so default-loaded
models fail with context/compaction errors. Preload bigger:

```bash
lms load <model-id> -c 32768 -y --identifier <model-id>
lms ps   # confirm CONTEXT and the exact identifier
```

The explicit `--identifier` matters: llmster auto-loads a plain-ID instance
at default context on API request, and requests won't route to a suffixed
instance (`<id>:2`). `--auto` is also available.

### Use models via llama.cpp (`llamacpp/…`)

Pick the model (or manage loads yourself): `llama-load qwopus`,
`llama-unload qwopus`, `llama-status`. Aliases: `qwopus ornith qwen4 lfm2
lfm26 lfmtool nemotron deepseek` (`daemon` also resolves to the 1.2B-Tool),
or full preset IDs. Router loads respect `presets.ini` tuning;
`--models-max 2` caps simultaneously loaded models.

### Daemon model (LFM2-1.2B-Tool, resident)

`load-on-startup = true` keeps the 1.2B-Tool loaded in the router for
instant small-text work via the API (`POST :9180/v1/chat/completions`,
model `LFM2-1.2B-Tool-GGUF`): sentence rewrites, summaries, extraction —
probe-verified near-instant and high quality. It is **not** reliable at
enum routing (puts commands in the route field); keep routing logic
deterministic in the caller (keyword/rules in your wrapper), and use the
8B LFM2 distill (`llama-load lfm2`, routed correctly zero-shot) only if an
LLM classifier is truly needed. An MCP wrapper now exists on top of this
daemon: `packages/llm-daemon-mcp/server.py`,
registered in OpenCode's global config as `llm-daemon` with tools
`rewrite_text`, `summarize_text`, `extract_fields`, `classify_route`
(rules-first, LLM fallback), and `daemon_status`. Verified live from
OpenCode (2026-12-09); see that directory's README.

### LocalWeave integration

LocalWeave's daemon/orchestrator backend now points at this router directly
(`LLM_HOST=localhost`, `LLM_PORT=9180` in both dev and deployed `.env`):

- Orchestrator + `daemon` model profile → **LFM2-8B distill preset**
  (probe: 7/7 JSON, ≤1.1 s warm — fits the 2.5 s orchestrator timeout;
  1.2B-Tool was format-flaky 5/7, Qwen4-MTP 3–6 s, 2.6B emitted no JSON).
  Fail-safe pass-through covers cold loads.
- `coder` profile → Qwopus preset; `instruct` profile → Ornith preset.
- Token-budget map entries added for the new preset IDs (dev code;
  deployed code syncs on next `localweave-update` deploy — interim behavior
  is identical because the 4096-token enhancement cap dominates).
- `app/scripts/lms-start.sh` now preloads `qwen3.5-4b-mtp` in LM Studio
  (the old distill file was deleted).
- Router `--models-max` is 3 so daemon + classifier + one big model co-reside.
- Verified live via `POST :9100/llm/orchestrate` (code → `code` 0.95,
  memory → `memory` + `check_memory_first`). Backups:
  deployed `.env.bak-20261209-021020`, `enhancement-rules.json.bak-20261209-021020`.

## Troubleshooting

| Symptom | Check | Fix |
|---|---|---|
| Model missing in OpenCode (`llamacpp/…`) | Is it in `presets.ini`? `llama-status` | Add preset section; linker reloads+syncs (or `curl '…:9180/models?reload=1'`) |
| Router `/v1/models` shows extra IDs | — | Expected: presets (+ `default` pseudo-entry) plus cached presets from `LLAMA_CACHE` describing duplicate weights. OpenCode uses preset IDs only |
| LM Studio chat: context/compaction error | `lms ps` → CONTEXT | Reload with `-c 32768` (above) |
| `401` from `:1234` | LM Studio Server Settings → Require Authentication | Currently off; if re-enabled, clients need a Bearer token (GUI → Manage Tokens) |
| `launchctl bootstrap` → `Input/output error` | `plutil -lint <plist>` | Transient bootout/bootstrap race: `bootout`, wait ~3 s, `bootstrap` again |
| `hf cache rm` says "Nothing to delete" | `hf cache ls` | Use the `model/` prefix: `hf cache rm -y model/<org>/<repo>` |
| `opencode-local-provider` plugin error returns | `grep "failed to load plugin" ~/.local/share/opencode/log/opencode.log` | V1-only plugin (npm latest 0.1.8); reinstall only after an upstream V2 release |
| Linker agent "not running" | — | Normal between 15-minute intervals |

Router mode is flagged experimental by llama.cpp; loopback-only binding
keeps exposure local.

## Backups and reverting

Config backups from setup (`cp <backup> ~/.config/opencode/opencode.json`):

- `opencode.json.pre-localfix-20261208-190208.bak` — before plugin removal / V2 conversion
- `opencode.json.pre-llamacpp-20261208-191527.bak` — before the `llamacpp` provider
- `opencode.json.pre-headroom-port-20261208-191648.bak` — before the `:8787` → `:8788` fix

## Disabling / uninstalling

```bash
launchctl bootout gui/$UID/com.localweave.llama-router
launchctl bootout gui/$UID/com.localweave.hf-link-models
# optional: rm the two plists in ~/Library/LaunchAgents/
# optional: remove symlinks in ~/.llama-router/models and ~/.lmstudio/models (symlinks only)
# optional: restore a config backup, or delete the `llamacpp` provider block
```
