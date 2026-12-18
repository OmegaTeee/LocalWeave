"""Persistent Chroma vector store adapter."""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import Any

from .retrieval import VectorCandidate


class ChromaVectorStore:
    """Keep Chroma-specific storage shapes out of core retrieval services."""

    def __init__(
        self,
        persist_directory: Path,
        *,
        collection_name: str = "localweave_repo_v1",
        client: Any | None = None,
    ) -> None:
        self.persist_directory = persist_directory
        self.collection_name = collection_name
        persist_directory.mkdir(parents=True, exist_ok=True)
        if client is None:
            import chromadb

            client = chromadb.PersistentClient(path=str(persist_directory))
        self.client = client
        self.collection = self._collection()

    def _collection(self) -> Any:
        return self.client.get_or_create_collection(
            name=self.collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def upsert(
        self,
        ids: list[str],
        documents: list[str],
        embeddings: list[list[float]],
        metadatas: list[dict[str, object]],
    ) -> None:
        if ids:
            self.collection.upsert(
                ids=ids,
                documents=documents,
                embeddings=embeddings,
                metadatas=metadatas,
            )

    def delete(self, ids: list[str]) -> None:
        if ids:
            self.collection.delete(ids=ids)

    def clear(self) -> None:
        with suppress(ValueError):
            self.client.delete_collection(self.collection_name)
        self.collection = self._collection()

    def query(self, embedding: list[float], n_results: int) -> list[VectorCandidate]:
        result = self.collection.query(
            query_embeddings=[embedding],
            n_results=n_results,
            include=["documents", "metadatas", "distances"],
        )
        ids = result.get("ids", [[]])[0]
        documents = result.get("documents", [[]])[0]
        metadatas = result.get("metadatas", [[]])[0]
        distances = result.get("distances", [[]])[0]
        return [
            VectorCandidate(
                chunk_id=chunk_id,
                text=document,
                metadata=metadata,
                score=1.0 - float(distance),
            )
            for chunk_id, document, metadata, distance in zip(
                ids,
                documents,
                metadatas,
                distances,
                strict=True,
            )
        ]
