---
name: ornith-rag
description: Use for conceptual or "where/how is this discussed" questions about a codebase — architecture, behavior, configuration — where semantic search over code+docs with citations beats grep. Routes to the qwenstack-rag MCP (rag_search/rag_ask) via LocalWeave, or the ornith-harness CLI. For exact symbol/reference work use Serena instead.
---

# Ornith RAG

RAG answers *where is this discussed and what do the files say* — fuzzy
semantic search (embed → rerank) over Git-tracked repo content, every hit
citable as `path:start-end`.

## Protocol

1. **Search**: `ornith-harness ask "<question>"` (memory + RAG + docs
   combined), or direct fleet tools via the bridge:
   `rag_search` (hits with path/lines/score/text), `rag_ask` (grounded
   answer), `rag_status` (index health: indexed_files, last_sync).
   HTTP equivalent: `POST http://localhost:9100/mcp/qwenstack-rag/tools/call`
   with JSON-RPC `tools/call`. The server is on-demand (`auto_start:
   false`) — start it via `POST /servers/qwenstack-rag/start` if stopped.
2. **Cite** every code claim as `[path:start-end]`. If hits are weak or
   contradictory, say so — don't synthesize from scores alone.
3. **Mind freshness**: `rag_status.last_sync` null/stale or a cold index
   means results may lag the tree; first search after a restart can trigger
   a sync (minutes). Fall back to Serena/grep for exact structural claims.
4. **Precedence**: RAG wins over memory on current code facts. Memory still
   wins on *why* (see `ornith-memory` skill).

## Scope limits

- Per-repo instances (`rag-dotfiles`, `rag-fontforge`, …) each need their
  own data dir; the default `qwenstack-rag` indexes the LocalWeave repo.
- `rag_propose_change` is LocalWeave-repo-only in practice (patches
  restricted to `rag/**`); never expect proposals for external repos.
- Serena for exact symbols/references/diagnostics; RAG for concepts/docs.
  Grep is fine for trivial single-file lookups.
