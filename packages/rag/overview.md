---
title: Local Gwen3 RAG Stack
author: IshaanLabs
draft: false
description: End-to-End Wikipedia QA with Qwen-Powered Retrieval-Augmented Generation
version: 1.0.0
link: https://github.com/IshaanLabs/QwenStack-RAG--Qwen3--Embeddings--Reranker
tags: [llm, agentic, local]
---

## Overview

`rag` contains **IshaanLabs/QwenStack-RAG**, a framework for turning local AI into an agentic system by integrating retrieval-augmented generation (RAG), embeddings, and re-ranking.

The stack grounds model answers in a project's actual code rather than relying on pre-training, and manages context so the model receives only the most relevant retrieved chunks. Key behaviors:

- **Deep codebase understanding:** retrieval reads related files across modules rather than only the current file.
- **Context compression:** the re-ranker feeds the main LLM only the most critical chunks.
- **Grounding and factuality:** answers are cited from the project's code.
- **Task decomposition:** prompts can chain planning, execution, and re-ranking steps.

## Components

The stack is a RAG pipeline built around Qwen's capabilities:

1. **Embeddings (Qwen Embeddings):** Convert code, documentation, and chat history into dense numerical vectors representing the meaning of the content. When a question is asked, the system searches the entire codebase for semantically similar chunks rather than only the last 4096 tokens.

2. **Retriever (Qwen-based):** Uses the embeddings to find the most relevant documents or code snippets from the indexed knowledge base for a given query.

3. **Re-Ranker (Advanced):** Basic retrieval (such as cosine similarity) may return many documents, but only a few are useful. The re-ranker takes the top K retrieved chunks and scores them for relevance, typically with a smaller model or a cross-encoder, before the main LLM generates an answer.

4. **Orchestrator (Agent Core):** Ties the stages together in the flow: Query → Retrieve → Re-Rank → Context → LLM Generation. It ensures the LLM receives only the most relevant retrieved context.

## How it fits the local LocalWeave router

The stack is designed to run alongside a local Qwen setup:

1. **Local LLM:** Run the local model via `llama.cpp` or `vllm`.
2. **Local Embeddings:** Use Qwen Embeddings locally to index code.
3. **Local Re-Ranker:** Run a smaller re-ranker locally for speed.

The flow is:

`User Query` → `Local Embedding Model` → `Local Vector DB` → `Re-Ranker` → `Local LLM` → `Final Answer`

## Status and next steps

- **Start small:** Index one module or directory rather than an entire monorepo.
- **Chunking strategy:** Use semantic chunking (splitting by function or class) rather than fixed character counts.
- **Hybrid retrieval:** Combine vector search with keyword search (BM25).
