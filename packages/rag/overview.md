---
title: LocalWeave RAG
description: Local semantic search over a repository, with cited answers
---

## Overview

`localweave-rag` answers questions about a repository from its actual files. It runs locally as an on-demand MCP server (`qwenstack-rag` in `configs/mcp-servers.json`). The design is based on [QwenStack-RAG](https://github.com/IshaanLabs/QwenStack-RAG--Qwen3--Embeddings--Reranker).

## How it works

1. **Sync:** lists the files git tracks, then re-indexes the ones that changed.
2. **Chunk:** splits Python by function and class, Markdown by heading, and JSON by top-level key. Other files are split into overlapping windows of lines.
3. **Embed:** `Qwen/Qwen3-Embedding-0.6B` turns each chunk into a vector, stored in ChromaDB.
4. **Search:** fetches the 20 nearest chunks, and `Qwen/Qwen3-Reranker-0.6B` picks the best 5.
5. **Answer** (`rag_ask` only): sends those chunks to Ornith through the router's `/v1` API and returns a cited answer.

Search is by meaning only; there is no keyword (BM25) search. For an exact name, use a code search tool.

Only tracked text files up to 1 MB are indexed. `.env*` files (except `.env.example`) and `*.local.json` are always skipped, as are folders named `data` or `logs`.

## Tools

| MCP tool | Purpose |
| --- | --- |
| `rag_search` | Matching chunks with path, lines and score |
| `rag_ask` | Cited answer written by Ornith |
| `rag_sync` | Update the index, or rebuild it with `full` |
| `rag_status` | Paths, models, file count and last sync |
| `rag_propose_change` | Save a proposed diff without applying it |

The `ragctl` command offers `sync`, `status`, `models ensure`, `proposal show` and `apply`.

**Known limitation:** proposals may only touch paths under a top-level `rag/` folder, a rule from the old repo layout. The package now lives in `packages/rag/`, so diffs to existing files are rejected.

## Configuration

RAG does not read the router's `.env` or use its `DATA_DIR`. Settings are `RAG_*` environment variables, defined in `localweave_rag/config.py` and normally set in the server's `env` block in `configs/mcp-servers.json`.

| Variable | Default | Notes |
| --- | --- | --- |
| `RAG_REPO_ROOT` | current folder | Repository to index. Under the router, this is the deployed clone, so uncommitted or undeployed work is not indexed |
| `RAG_DATA_DIR` | `~/.localweave/rag` | Index and proposals. Give each repository its own folder |
| `RAG_LOCALWEAVE_URL` | `http://127.0.0.1:9100/v1` | Used by `rag_ask` and `rag_propose_change` |
| `RAG_LOCALWEAVE_TOKEN` | empty | Client API key; keep it in the keyring |
| `RAG_ORNITH_MODEL` | `ornith-1.5-9b` | Set to `ornith` for the llama router |
| `RAG_ORNITH_SKIP_LMS_LOAD` | `false` | Set to `true` with the llama router, which loads models itself. Otherwise RAG tries to load Ornith with LM Studio |

## Setup and tests

RAG needs torch and sentence-transformers, so it installs separately from the core package:

```bash
pip install -e packages/rag pytest pytest-asyncio
pytest packages/rag/tests              # CI does not run these
RAG_LIVE=1 pytest packages/rag/tests   # also uses the real models
```
