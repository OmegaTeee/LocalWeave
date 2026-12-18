from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from localweave_rag.config import RagSettings
from localweave_rag.retrieval import SearchHit
from localweave_rag.server import mcp
from localweave_rag.service import RagService


@dataclass
class FakeReport:
    added_files: int = 1
    updated_files: int = 0
    deleted_files: int = 0
    indexed_chunks: int = 2
    rebuilt: bool = False


class FakeIndexer:
    def __init__(self) -> None:
        self.calls = 0

    def sync(self, *, full: bool = False) -> FakeReport:
        self.calls += 1
        return FakeReport(rebuilt=full)


class FakeRetrieval:
    def search(self, query: str, top_k: int = 5) -> list[SearchHit]:
        return [SearchHit("id", "rag/a.py", 1, 2, "run", 0.9, f"ctx:{query}")]


class FakeOrnith:
    async def ask(self, query: str, context: str) -> str:
        assert "rag/a.py:1-2" in context
        return f"answer:{query}"

    async def propose(self, request: str, context: str) -> dict[str, Any]:
        return {
            "summary": request,
            "patch": "diff --git a/rag/a.py b/rag/a.py\n",
            "tests": [],
        }


class FakeProposalStore:
    def create(self, **kwargs: Any) -> Any:
        return type(
            "Proposal",
            (),
            {
                "to_dict": lambda self: {
                    "id": "proposal",
                    "digest": "abc",
                    "summary": kwargs["summary"],
                }
            },
        )()


@pytest.mark.asyncio
async def test_service_lazy_sync_is_coalesced(tmp_path: Path) -> None:
    indexer = FakeIndexer()
    service = RagService(
        RagSettings(repo_root=tmp_path, data_dir=tmp_path / "data"),
        indexer=indexer,
        retrieval=FakeRetrieval(),
        ornith=FakeOrnith(),
        proposals=FakeProposalStore(),
        clock=lambda: 10.0,
    )

    await service.search("one")
    await service.search("two")

    assert indexer.calls == 1


@pytest.mark.asyncio
async def test_service_ask_returns_grounded_citations(tmp_path: Path) -> None:
    service = RagService(
        RagSettings(repo_root=tmp_path, data_dir=tmp_path / "data"),
        indexer=FakeIndexer(),
        retrieval=FakeRetrieval(),
        ornith=FakeOrnith(),
        proposals=FakeProposalStore(),
    )

    result = await service.ask("question")

    assert result == {
        "answer": "answer:question",
        "citations": ["rag/a.py:1-2"],
    }


@pytest.mark.asyncio
async def test_mcp_exposes_bounded_tools_without_apply() -> None:
    tools = {tool.name: tool for tool in await mcp.list_tools()}

    assert set(tools) == {
        "rag_search",
        "rag_ask",
        "rag_sync",
        "rag_status",
        "rag_propose_change",
    }
    assert "rag_apply" not in tools
    search_schema = tools["rag_search"].parameters
    assert search_schema["additionalProperties"] is False
    assert search_schema["properties"]["top_k"]["maximum"] == 10
    assert tools["rag_search"].annotations.read_only_hint is True
    assert tools["rag_sync"].annotations.read_only_hint is False
