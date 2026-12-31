# ornith-harness

Local grounded-Q&A harness: deterministic evidence gathering over
**session memory + RAG + doc inventory**, synthesized by **Ornith** via the
llama-router — plus read-only doc-update drafting. The model never makes
tool calls or shells out; the harness does the looking, Ornith does the
reading.

## Usage

```zsh
ornith-harness status
ornith-harness ask "how does the circuit breaker open and recover?"
ornith-harness ask "where did we leave off on the dashboard work?" --json
ornith-harness draft docs/guides/operations.md "add a note about the harness"
ornith-harness probe   # tool-call transport (native/raw-text) + reasoning check
ornith-harness serena --health   # serena version/adapter/projects + health-checks
python3 utilities/ornith-harness/evals/run.py --repeat 1   # scored ask suite
```

`ask`/`draft` append one JSONL entry per run to
`~/.localweave/ornith-harness/transcripts.jsonl` (override with
`ORNITH_HARNESS_TRANSCRIPT`; `--no-transcript` on `ask` disables). The eval
suite (`evals/tasks.json`) checks answers for expected content, citation
format, and evidence counts; results land in `evals/results/*.json`.

Config via env: `LOCALWEAVE_URL` (default `http://localhost:9100`),
`LLAMA_ROUTER_URL` (default `http://127.0.0.1:9180`), `ORNITH_MODEL`
(default `ornith`), `ORNITH_HARNESS_WORKDIR` (doc-inventory root).

## How `ask` works

1. **Memory** — `POST /sessions/search` (cross-client by default; `--scoped
   --client <name>` restricts). Decisions/history; may be stale.
2. **RAG** — starts `qwenstack-rag` via the LocalWeave API if stopped, then
   `rag_search`. Current repo truth, cited `path:start-end`.
3. **Docs** — cli-coder `doc_inventory`, top matches by keyword overlap,
   with stale flags.
4. **Synthesis** — Ornith (`:9180`) answers from the evidence pack only,
   under the skill protocol: memory for intent, RAG wins on code facts,
   stale docs flagged, everything cited, "insufficient evidence" over
   invention. `--json` emits answer + structured evidence.

`draft` calls cli-coder `draft_doc_update` and prints the proposal.
**Read-only by design** — proposals are never applied by this tool.

## Clean workflow (plan/act modes)

`ornith-harness clean` manages stale docs in two phases, mirroring
OpenCode's plan/build agents: **plan** (default) inventories stale living
docs (≥99 days, archives excluded), offers a numbered picklist with
inbound-link counts, and writes a hashed plan file — **act** mode executes
an approved plan after revalidation, with `--dry-run` printing the exact
`git rm` commands first. Deletion follow-ups (commit → deploy → RAG sync)
are printed, never auto-run. Full walkthrough: [USER-GUIDE.md](USER-GUIDE.md).

## Skills

`skills/` holds three agent skills mirroring the harness protocol —
`ornith-memory`, `ornith-rag`, `ornith-docs` — for agents that call the
underlying tools directly. `.agents/skills/` at the repo root links to them, so
they load only in this project and are not copied into global agent folders.

## Install

```zsh
./install.sh   # links harness.py to ~/.local/bin/ornith-harness
```
