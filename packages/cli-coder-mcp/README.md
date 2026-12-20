# cli-coder-mcp

Read-only CLI coder shell MCP server: typed, guarded access to local repo
tooling (git, rtk grep, ast-grep, difft, scc) for frontier-model delegation.
The frontier model plans and reviews; this server executes bounded,
schema-validated read-only operations and returns compact structured
results. Local models (llama.cpp router presets) only *summarize output*
and *draft commit messages* inside the server — they never generate shell
commands.

## Trust model (MVP: read-only)

- **Argv only.** Every subprocess is an argv array built in code; no shell
  strings, no interpolation. User-supplied pattern/rev/lang tokens are
  validated (no leading `-`, no control chars).
- **Workdir jail.** `workdir` resolves to a real directory; every `path`
  argument must resolve inside it. The caller picks the root — this is a
  footgun guard, not a sandbox against a malicious caller.
- **Read-only catalog.** No mutating tools in this MVP. Git writes,
  file writes, and generic command running are deliberately absent
  (phase 2: approval-gated mutating tier — see below).
- **Caps.** Per-command timeout (`CLI_CODER_TIMEOUT`, default 30s);
  per-tool output cap (`CLI_CODER_MAX_OUTPUT`, default 12000 chars) with
  explicit `truncated` flags; result-count caps per tool.
- **Model budgets.** Input caps for model-backed tools come from the live
  `n_ctx` the router reports at `/models` (per slot), so raising `c` in
  `presets.ini` widens them. Ornith calls get extra output budget for its
  thinking. `draft_doc_update` sizes `max_tokens` to hold the whole rewrite,
  refuses docs too large to fit (instead of cutting out the middle), and
  returns `complete: false` when the output was cut off. Model-call timeouts
  scale with prompt size, from `CLI_CODER_TIMEOUT` up to
  `CLI_CODER_DRAFT_TIMEOUT`.
- **Audit.** Every call appends one JSON line to
  `~/.llama-router/logs/cli-coder-audit.jsonl` (tool, args summary, exit
  code, duration, output size). Best-effort; never breaks the tool.
- **Env scrub.** Subprocesses get a minimal env (PATH/HOME/LANG only).

## Tools

| Tool | Args | Returns |
|---|---|---|
| `git_status` | `workdir="."` | branch, upstream, ahead/behind, changed entries (cap 200) |
| `git_log` | `workdir="."`, `n=10`, `path=""` | `[{hash, subject}]` |
| `grep_text` | `pattern`, `workdir="."`, `path="."`, `max_results=100` | matched lines via `rtk grep` (exit 1 = no matches, not an error) |
| `ast_search` | `pattern`, `workdir="."`, `lang=""`, `path="."`, `max_results=50` | ast-grep matches `[{file, line, text}]` (JSON mode with text fallback) |
| `diff_review` | `workdir="."`, `rev="HEAD"`, `staged=false` | changed files + difft-formatted diff (ansi-stripped, capped); raw git diff if difft missing |
| `code_count` | `workdir="."`, `path="."`, `by_file=false` | scc totals + top languages (+ per-file list on request) |
| `summarize_output` | `text`, `max_sentences=3` | daemon-model summary — pair with catalog tools to keep raw dumps out of the caller's context |
| `summarize_file` | `path`, `workdir="."`, `max_sentences=3`, `engine="daemon"` | Server reads the file itself and summarizes (`engine`: `daemon`\|`ornith`); flags `input_truncated` |
| `extract_fields_file` | `path`, `fields[]`, `workdir="."` | JSON fields extracted from a file the server reads itself |
| `doc_inventory` | `workdir="."`, `path="."`, `max_docs=100` | Markdown docs with size, last-commit date, and stale flag (untouched >30d while code moved) |
| `draft_doc_update` | `path`, `instruction`, `workdir="."` | Ornith full-document revision proposal (draft only, never applied) |
| `draft_commit_message` | `workdir="."`, `staged=true` | Ornith-drafted subject+bullets for the (staged) diff; changes nothing |

## Run / register

Runs on promthub's deployed venv Python (has `fastmcp` + `httpx`):

```bash
python3 \
  packages/cli-coder-mcp/server.py
```

OpenCode (global):

```bash
opencode mcp add cli-coder --global \
  --env LLAMA_ROUTER_URL=http://127.0.0.1:9180 \
  -- python3 \
     packages/cli-coder-mcp/server.py
opencode mcp list   # expect: cli-coder connected
```

## Env vars

| Var | Default | Purpose |
|---|---|---|
| `LLAMA_ROUTER_URL` | `http://127.0.0.1:9180` | llama.cpp router base URL |
| `LLAMA_DAEMON_MODEL` | `daemon` | Summarizer preset alias |
| `LLAMA_ORNITH_MODEL` | `ornith` | Commit-drafting preset alias |
| `CLI_CODER_TIMEOUT` | `30` | Per-command timeout, seconds (floor for model calls) |
| `CLI_CODER_DRAFT_TIMEOUT` | `1500` | Ceiling for one model call, seconds (ornith-harness waits this + 60) |
| `CLI_CODER_MAX_OUTPUT` | `12000` | Per-tool output cap, chars |
| `CLI_CODER_AUDIT_LOG` | `~/.llama-router/logs/cli-coder-audit.jsonl` | Audit log path |

Required binaries on PATH: `git` (always), `rtk` (grep_text), `sg`/`ast-grep`
(ast_search), `difft` (diff_review formatting; raw fallback), `scc`
(code_count). Missing binaries fail that tool with an install hint, not
the whole server.

## Phase 2 candidates (not in MVP)

- Approval-gated mutating tier: `git_add`, `git_commit` (confirm param),
  allowlisted `run_command` with argv validation + denylist.
- File-ingesting transforms added (`summarize_file`, `extract_fields_file`); shared helpers with `llm-daemon-mcp` still duplicated.
- Registration in localweave's MCP fleet (`configs/mcp-servers.json (deploy tree)`)
  so bridge clients get it through the router like `qwenstack-rag`.
