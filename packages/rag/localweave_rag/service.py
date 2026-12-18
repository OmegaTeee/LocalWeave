"""Composition and application services shared by MCP and CLI surfaces."""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict
from functools import lru_cache
from typing import Any

from .config import RagSettings
from .index import CorpusPolicy, IndexManifest, RepositoryIndexer
from .models import QwenReranker, SentenceTransformerEmbedder
from .ornith import OrnithClient, OrnithLoader
from .proposals import ProposalStore
from .retrieval import RetrievalService, estimate_tokens, pack_context
from .vector_store import ChromaVectorStore


class RagService:
    """Coordinate lazy synchronization, retrieval, generation, and proposals."""

    def __init__(
        self,
        settings: RagSettings,
        *,
        indexer: Any,
        retrieval: Any,
        ornith: Any,
        proposals: Any,
        manifest: IndexManifest | None = None,
        clock=time.monotonic,
    ) -> None:
        self.settings = settings
        self.indexer = indexer
        self.retrieval = retrieval
        self.ornith = ornith
        self.proposals = proposals
        self.manifest = manifest
        self.clock = clock
        self._sync_lock = asyncio.Lock()
        self._last_sync: float | None = None
        self._last_report: dict[str, object] | None = None

    async def sync(self, *, full: bool = False) -> dict[str, object]:
        async with self._sync_lock:
            report = await asyncio.to_thread(self.indexer.sync, full=full)
            self._last_sync = self.clock()
            self._last_report = asdict(report)
            return self._last_report

    async def _ensure_synced(self) -> None:
        if (
            self._last_sync is not None
            and self.clock() - self._last_sync < self.settings.sync_ttl_seconds
        ):
            return
        await self.sync()

    async def search(self, query: str, top_k: int = 5) -> list[dict[str, object]]:
        await self._ensure_synced()
        hits = await asyncio.to_thread(self.retrieval.search, query, top_k)
        return [asdict(hit) for hit in hits]

    async def _context(self, query: str) -> tuple[str, list[str]]:
        await self._ensure_synced()
        hits = await asyncio.to_thread(self.retrieval.search, query, 5)
        fixed_prompt_budget = estimate_tokens(query) + 512
        packed = pack_context(
            hits,
            max_tokens=max(1, self.settings.max_input_tokens - fixed_prompt_budget),
        )
        return packed.text, packed.citations

    async def ask(self, query: str) -> dict[str, object]:
        context, citations = await self._context(query)
        answer = await self.ornith.ask(query, context)
        return {"answer": answer, "citations": citations}

    async def propose(
        self,
        request: str,
        paths: list[str] | None = None,
    ) -> dict[str, object]:
        hint = f"\nRelevant path hints: {', '.join(paths)}" if paths else ""
        context, citations = await self._context(f"{request}{hint}")
        generated = await self.ornith.propose(request, context)
        proposal = self.proposals.create(
            summary=generated["summary"],
            patch=generated["patch"],
            tests=generated["tests"],
            citations=citations,
        )
        return proposal.to_dict()

    async def status(self) -> dict[str, object]:
        entries = self.manifest.all() if self.manifest else {}
        return {
            "repo_root": str(self.settings.repo_root),
            "data_dir": str(self.settings.data_dir),
            "indexed_files": len(entries),
            "last_sync": self._last_sync,
            "last_report": self._last_report,
            "embedding_model": self.settings.embedding_model,
            "reranker_model": self.settings.reranker_model,
            "ornith_model": self.settings.ornith_model,
            "device": self.settings.device,
        }


def build_service(settings: RagSettings | None = None) -> RagService:
    settings = settings or RagSettings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    embedder = SentenceTransformerEmbedder(
        settings.embedding_model,
        device=settings.device,
    )
    vectors = ChromaVectorStore(settings.chroma_dir)
    manifest = IndexManifest(settings.manifest_path)
    indexer = RepositoryIndexer(
        repo_root=settings.repo_root,
        policy=CorpusPolicy(settings.repo_root, settings.max_file_bytes),
        embedder=embedder,
        vector_store=vectors,
        manifest=manifest,
        chunk_chars=settings.chunk_chars,
        chunk_overlap_lines=settings.chunk_overlap_lines,
    )
    reranker = QwenReranker(settings.reranker_model, device=settings.device)
    retrieval = RetrievalService(
        embedder,
        vectors,
        reranker,
        candidate_count=settings.retrieval_candidates,
        default_top_k=settings.rerank_top_k,
    )
    loader = OrnithLoader(
        lms_bin=settings.lms_bin,
        lock_path=settings.data_dir / "ornith-load.lock",
        model_key=settings.ornith_model_key,
        identifier=settings.ornith_model,
        context_length=settings.ornith_context_length,
        parallel=settings.ornith_parallel,
        gpu=settings.ornith_gpu,
        timeout=settings.model_load_timeout,
        skip_load=settings.ornith_skip_lms_load,
    )
    ornith = OrnithClient(
        base_url=settings.localweave_url,
        token=settings.localweave_token,
        loader=loader,
        model=settings.ornith_model,
        max_tokens=settings.max_output_tokens,
    )
    proposals = ProposalStore(settings.proposals_dir, settings.repo_root)
    return RagService(
        settings,
        indexer=indexer,
        retrieval=retrieval,
        ornith=ornith,
        proposals=proposals,
        manifest=manifest,
    )


@lru_cache
def get_service() -> RagService:
    return build_service()
