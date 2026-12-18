"""Dense retrieval, reranking, and context packing."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class VectorCandidate:
    chunk_id: str
    text: str
    metadata: dict[str, object]
    score: float


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: str
    path: str
    start_line: int
    end_line: int
    symbol: str | None
    score: float
    text: str


@dataclass(frozen=True, slots=True)
class PackedContext:
    text: str
    citations: list[str]
    token_count: int


class QueryEmbedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class VectorReader(Protocol):
    def query(
        self, embedding: list[float], n_results: int
    ) -> list[VectorCandidate]: ...


class CandidateReranker(Protocol):
    def rerank(
        self, query: str, candidates: list[VectorCandidate], top_k: int
    ) -> list[tuple[VectorCandidate, float]]: ...


class RetrievalService:
    """Retrieve dense candidates, rerank them, and return cited hits."""

    def __init__(
        self,
        embedder: QueryEmbedder,
        vector_store: VectorReader,
        reranker: CandidateReranker,
        *,
        candidate_count: int = 20,
        default_top_k: int = 5,
    ) -> None:
        self.embedder = embedder
        self.vector_store = vector_store
        self.reranker = reranker
        self.candidate_count = candidate_count
        self.default_top_k = default_top_k

    def search(self, query: str, top_k: int | None = None) -> list[SearchHit]:
        limit = self.default_top_k if top_k is None else max(1, min(top_k, 20))
        embedding = self.embedder.embed([query])[0]
        candidates = self.vector_store.query(embedding, self.candidate_count)
        ranked = self.reranker.rerank(query, candidates, limit)
        return [
            SearchHit(
                chunk_id=candidate.chunk_id,
                path=str(candidate.metadata["path"]),
                start_line=int(str(candidate.metadata["start_line"])),
                end_line=int(str(candidate.metadata["end_line"])),
                symbol=(
                    str(candidate.metadata["symbol"])
                    if candidate.metadata.get("symbol")
                    else None
                ),
                score=score,
                text=candidate.text,
            )
            for candidate, score in ranked
        ]


def estimate_tokens(text: str) -> int:
    """Conservative local estimate that avoids loading a generation tokenizer."""

    return max(1, math.ceil(len(text) / 4))


def pack_context(
    hits: list[SearchHit],
    *,
    max_tokens: int,
    token_counter=estimate_tokens,
) -> PackedContext:
    """Pack ranked hits without exceeding the generation input budget."""

    sections: list[str] = []
    citations: list[str] = []
    used = 0
    for hit in hits:
        citation = f"{hit.path}:{hit.start_line}-{hit.end_line}"
        symbol = f" symbol={hit.symbol}" if hit.symbol else ""
        section = f"[{citation}{symbol}]\n{hit.text}"
        tokens = token_counter(section)
        if used + tokens > max_tokens:
            continue
        sections.append(section)
        citations.append(citation)
        used += tokens
    return PackedContext("\n\n".join(sections), citations, used)
