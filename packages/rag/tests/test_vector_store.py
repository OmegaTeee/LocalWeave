from __future__ import annotations

from pathlib import Path
from typing import Any

from localweave_rag.vector_store import ChromaVectorStore


class FakeCollection:
    def __init__(self) -> None:
        self.upserts: list[dict[str, Any]] = []
        self.deleted: list[str] = []

    def upsert(self, **kwargs: Any) -> None:
        self.upserts.append(kwargs)

    def delete(self, *, ids: list[str]) -> None:
        self.deleted.extend(ids)

    def query(self, **_kwargs: Any) -> dict[str, list[list[Any]]]:
        return {
            "ids": [["chunk"]],
            "documents": [["body"]],
            "metadatas": [[{"path": "rag/a.py", "start_line": 1, "end_line": 2}]],
            "distances": [[0.25]],
        }


class FakeClient:
    def __init__(self) -> None:
        self.collection = FakeCollection()
        self.deleted_collections: list[str] = []

    def get_or_create_collection(self, **_kwargs: Any) -> FakeCollection:
        return self.collection

    def delete_collection(self, name: str) -> None:
        self.deleted_collections.append(name)
        self.collection = FakeCollection()


def test_chroma_adapter_normalizes_store_shapes(tmp_path: Path) -> None:
    client = FakeClient()
    store = ChromaVectorStore(tmp_path / "chroma", client=client)

    store.upsert(
        ["chunk"],
        ["body"],
        [[0.1, 0.2]],
        [{"path": "rag/a.py", "start_line": 1, "end_line": 2}],
    )
    hits = store.query([0.1, 0.2], 5)

    assert client.collection.upserts[0]["ids"] == ["chunk"]
    assert hits[0].chunk_id == "chunk"
    assert hits[0].score == 0.75


def test_chroma_clear_recreates_collection(tmp_path: Path) -> None:
    client = FakeClient()
    store = ChromaVectorStore(tmp_path / "chroma", client=client)

    store.clear()

    assert client.deleted_collections == ["localweave_repo_v1"]
    assert store.collection is client.collection
