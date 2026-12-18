---
name: ornith-docs
description: Use when a task involves user documentation health — finding stale docs, drafting updates, or checking whether docs match the code. Routes to cli-coder doc_inventory (staleness) and draft_doc_update (read-only Ornith proposals) via LocalWeave, or the ornith-harness CLI. Proposals are never auto-applied.
---

# Ornith Docs

Living docs drift: a doc untouched >30 days while code moved is flagged
stale. The workflow is *inventory → draft locally → human reviews → apply
manually*. Ornith (via cli-coder) drafts; it never applies.

## Protocol

1. **Inventory**: `ornith-harness status` for health, or cli-coder
   `doc_inventory` (bridge fleet tool / `POST /mcp/cli-coder/tools/call`):
   returns size, last-commit date, days-since-doc, stale flag per doc.
   Prioritize stale *living* docs (guides, module docs) over historical
   ADRs/notes, which are archives, not obligations.
2. **Draft**: `ornith-harness draft <doc-path> "<instruction>"` or
   cli-coder `draft_doc_update`. The output is a full-document *proposal*.
   Prefer structural fixes (delete stale prose) over annotations like
   `HISTORICAL:` (repo pruning policy: git history is the archive).
3. **Review before applying**: diff the proposal against current code/docs;
   if code and docs disagree, trust the code and fix the doc. Apply by
   hand (or via a frontier agent working from the reviewed proposal),
   update `docs/guides/` in place (exactly three guide files — never add
   new ones), and add the CHANGELOG bullet.
4. **Fast comprehension**: cli-coder `summarize_file` (engine `daemon` for
   quick, `ornith` for long/technical) and `extract_fields_file` keep raw
   bulk out of the requesting agent's context.

## Cleanup workflow (plan/act modes)

Deleting stale docs is a two-phase, mode-gated flow — never delete files
ad hoc from an agent session:

1. **Plan** (default mode): `ornith-harness clean` lists stale living docs
   (≥99 days; archives excluded unless `--include-archives`), pick from the
   numbered list, and it writes a hashed plan JSON with inbound-link
   snapshots. Nothing is deleted.
2. **Execute** (user switches first): the *user* runs
   `ornith-harness mode act` (or `--mode act`), then
   `clean --execute <plan-id> --dry-run` to preview exact `git rm` commands,
   then without `--dry-run` to execute. Execution re-validates hashes,
   links, and staleness; plans are single-use and auto-revert the mode to
   plan afterwards. If the user has not switched modes, stop at the plan
   and report its id — executing deletions yourself is out of bounds.

## Grounding

For "what do the docs say vs what does the code do" questions, combine this
skill with `ornith-rag` (code evidence) and `ornith-memory` (past intent):
the harness `ask` command assembles all three with citations and staleness
flags in one pass. Warm Ornith first (`llama-load ornith`) — cold loads
time out; the resident `daemon` engine answers instantly for quick jobs.
