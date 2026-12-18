"""Opt-in smoke test for downloaded Qwen models and the local Ornith route."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from localweave_rag.config import RagSettings
from localweave_rag.service import build_service

pytestmark = pytest.mark.skipif(
    os.getenv("RAG_LIVE") != "1",
    reason="set RAG_LIVE=1 to exercise local models and LM Studio",
)


@pytest.mark.asyncio
async def test_live_sync_search_and_ornith_answer(tmp_path: Path) -> None:
    settings = RagSettings(
        repo_root=Path(__file__).resolve().parents[2],
        data_dir=tmp_path / "rag-data",
    )
    service = build_service(settings)

    report = await service.sync()
    hits = await service.search("Where is the RAG MCP server defined?", top_k=3)
    answer = await service.ask("Where is the RAG MCP server defined?")

    assert report["indexed_chunks"] > 0
    assert hits
    assert answer["answer"]
    assert answer["citations"]
