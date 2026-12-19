# User Guide — Ornith Harness

Local grounded-Q&A and doc-maintenance harness. Deterministic evidence
gathering (memory + RAG + doc inventory) with Ornith doing the synthesis —
the model never calls tools or runs commands itself.

## Quick start

```zsh
ornith-harness status        # health of memory / RAG / cli-coder / Ornith
ornith-harness probe         # tool-call transport + reasoning check
ornith-harness ask "how does the circuit breaker open and recover?"
ornith-harness draft docs/guides/operations.md "add a note about X"   # read-only proposal
```

Works from any directory. Prerequisites: LocalWeave daemon (`:9100`) and
llama-router (`:9180`) running; the harness auto-starts `qwenstack-rag`
when needed (first Ornith call cold-loads the model, ~20–60 s once).

## Ask: grounded Q&A

`ask` gathers, in order: session-memory search (decisions/history), RAG
search (current repo truth, cited `path:start-end`), Deja transcript recall
(prior agent sessions across harnesses — narrative only, cited
`[transcript:<agent> <date>]`), and doc inventory (staleness flags) — then
Ornith answers **from that evidence only**:

- Memory decides *intent/rationale*; RAG wins on current code facts
- Transcripts explain *who tried what*, never overriding current facts
- Stale docs are flagged in the answer, not silently trusted
- Insufficient evidence is reported as such, never invented around

```zsh
ornith-harness ask "where did we leave off on the dashboard work?"
ornith-harness ask "which model is the orchestrator?" --json   # + structured evidence
ornith-harness ask "..." --no-rag   # skip a source (--no-memory/--no-deja too)
ornith-harness ask "..." --scoped --client claude-code   # memory scoped to one client
```

Every `ask`/`draft` appends a JSONL transcript entry to
`~/.localweave/ornith-harness/transcripts.jsonl` (`--no-transcript` to skip;
`ORNITH_HARNESS_TRANSCRIPT` overrides the path).

## Modes: plan and act (like OpenCode's plan/build agents)

The harness has two modes. **plan** is the default and can never mutate
anything. **act** can execute an approved cleanup plan — and nothing else.

```zsh
ornith-harness mode            # show effective mode + where it came from
ornith-harness mode act        # switch (persistent)
ornith-harness mode plan       # switch back
```

Precedence: `--mode` flag > `ORNITH_HARNESS_MODE` env > config file
(`~/.localweave/ornith-harness/config.json`) > `plan`. After a successful
plan execution, a config-set `act` mode automatically reverts to `plan`.

## Clean: stale-doc cleanup workflow

`clean` manages stale documents in two phases — plan, then (separately)
execute. This is the safe way to delete the docs `doc_inventory` flags
(untouched >30 days while code moved; default threshold here is **99 days**).

### Phase 1 — plan (default mode, nothing is deleted)

```zsh
ornith-harness clean                    # interactive picklist
ornith-harness clean --select 1,3,5-8   # scripted selection (same syntax)
ornith-harness clean --min-days 30 --include-archives
```

Output is a numbered table: age, size, inbound-link count, path. Archives
(`docs/architecture/`, `docs/superpowers/`) are excluded by
default — they're frozen history, not maintenance debt; `--include-archives`
lists them too. Selection accepts numbers, ranges (`5-8`), lists
(`1,3,5-8`), `all`, or `q` to quit. For each pick it previews inbound links
(files that reference the path — delete with eyes open).

The result is a **plan file** in `~/.localweave/ornith-harness/plans/` with
per-file content hashes, tracked status, and inbound-link snapshots.

### Phase 2 — execute (act mode only)

```zsh
ornith-harness clean --execute <plan-id> --dry-run   # preview exact commands
ornith-harness clean --execute <plan-id> --mode act  # execute (asks first)
```

Execution **re-validates every file** before touching it: content hash
unchanged since the plan, inbound links unchanged, still stale. Drifted
files are skipped with a reason. `--dry-run` prints the exact
`git rm`/`rm` commands and exits. Real execution asks for confirmation
unless `--yes` (scripted use). A plan runs **once** — re-execution is
refused. Afterwards the plan is marked `executed` with per-file results.

### After executing: the follow-up steps (not automatic)

Deletions land in your dev checkout only. To propagate:

1. Review `git status`; commit the deletions (+ CHANGELOG bullet)
2. Deploy: `./app/scripts/localweave-update.zsh` (repo root)
3. RAG re-syncs the deployed tree automatically on next search, or force
   it via the `rag_sync` MCP tool — verify with `ornith-harness status`
   (indexed-file count should drop)

**Rollback:** before committing, `git checkout -- <path>` restores a file.
After committing, `git revert` the cleanup commit. RAG picks the restore
up on its next sync either way.

### Refusals you may hit (all intentional)

- *"refusing to execute in mode='plan'"* — switch with `mode act` or `--mode act`
- *"content changed since plan"* / *"inbound links changed"* — the file moved
  since you planned; make a fresh plan
- *"already executed"* — plans are single-use; create a new one
- *"refusing to execute without a TTY confirm"* — pass `--yes` in scripts

## Draft: read-only doc proposals

```zsh
ornith-harness draft docs/guides/operations.md "add a note about the harness"
```

Runs cli-coder `draft_doc_update` over direct stdio (the fleet proxy caps
Ornith-backed tools — direct spawn avoids it; full-doc revisions take
~1–2 min). Output is a **proposal only, never applied**. Review it, apply
by hand if accepted, update guides in place.

## Evals

```zsh
python3 utilities/ornith-harness/evals/run.py --repeat 1
```

Scores `ask` answers against `evals/tasks.json` (expected content,
citation format, minimum evidence). Run after model/preset/prompt changes;
reports land in `evals/results/`. Exit code non-zero if any task fails.

## Skills

Three global skills mirror this protocol for agents that call the tools
directly (installed by `./install.sh` into `~/.claude/skills` +
`~/.agents/skills` as symlinks):

- `ornith-memory` — prior decisions first, verify facts, write back conclusions only
- `ornith-rag` — conceptual/code questions with citations; RAG wins on facts
- `ornith-docs` — stale-doc inventory, draft-don't-apply, cleanup via plan/act

## Serena status

```zsh
ornith-harness serena                 # version, shell-adapter registration, per-project summary
ornith-harness serena fontforge --health   # + timed `serena project health-check`
```

Read-only. Projects default to the LocalWeave fleet entries
(`serena-*` in `configs/mcp-servers.json (deploy tree)`); positional names/paths
filter or extend the list. Per project it reports fleet status, language
servers and ignored-path count from `.serena/project.yml`, cache size and
index age (newest cache mtime), and memory count — plus whether the
`shell` adapter is registered in Serena's venv. The adapter itself lives
at `~/workspaces/dotfiles/scripts/serena-shell-adapter/` (SolidLSP
entry-point package launching `shell-lsp` for `.sh/.bash/.zsh`); after
`uv tool upgrade serena-agent` it must be reinstalled into the venv.
Updating project details still means editing `.serena/project.yml`
directly, then `serena project index <path>` and restarting the fleet
instance — this subcommand only reports state.

## Config & env

| Var | Default | Purpose |
|---|---|---|
| `LOCALWEAVE_URL` | `http://localhost:9100` | memory/RAG/cli-coder APIs |
| `LLAMA_ROUTER_URL` | `http://127.0.0.1:9180` | Ornith synthesis |
| `ORNITH_MODEL` | `ornith` | synthesis alias |
| `ORNITH_HARNESS_WORKDIR` | repo root | doc-inventory root |
| `ORNITH_HARNESS_TRANSCRIPT` | `~/.localweave/ornith-harness/transcripts.jsonl` | transcript path |
| `ORNITH_HARNESS_MODE` | — | `plan`/`act` override |

Troubleshooting: RAG 504s during a sync are transient — retry once warm.
Ornith cold-load timeouts disappear after the first call. `status` shows
which backend is unhappy.
