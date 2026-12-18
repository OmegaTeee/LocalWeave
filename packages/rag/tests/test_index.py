from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from localweave_rag.chunking import chunk_file
from localweave_rag.index import (
    CorpusPolicy,
    IndexManifest,
    RepositoryIndexer,
)


class FakeEmbedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(len(text)), float(text.count("def "))] for text in texts]


class FakeVectorStore:
    def __init__(self) -> None:
        self.records: dict[str, tuple[str, list[float], dict[str, object]]] = {}

    def upsert(
        self,
        ids: list[str],
        documents: list[str],
        embeddings: list[list[float]],
        metadatas: list[dict[str, object]],
    ) -> None:
        for item in zip(ids, documents, embeddings, metadatas, strict=True):
            chunk_id, document, embedding, metadata = item
            self.records[chunk_id] = (document, embedding, metadata)

    def delete(self, ids: list[str]) -> None:
        for chunk_id in ids:
            self.records.pop(chunk_id, None)

    def clear(self) -> None:
        self.records.clear()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "rag-tests@example.invalid")
    _git(tmp_path, "config", "user.name", "RAG Tests")
    return tmp_path


@pytest.mark.parametrize(
    ("relative_path", "eligible"),
    [
        ("app/router/main.py", True),
        ("docs/guides/features.md", True),
        ("app/configs/mcp-servers.json", True),
        ("app/.env.example", True),
        ("app/.env", False),
        ("app/configs/api-keys.json", False),
        (".mcp.local.json", False),
        ("node_modules/pkg/index.js", False),
        ("app/.venv/lib/module.py", False),
        ("data/cache.db", False),
        ("image.png", False),
    ],
)
def test_corpus_policy_is_fail_closed(
    tmp_path: Path, relative_path: str, eligible: bool
) -> None:
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("content")

    assert CorpusPolicy(tmp_path).is_eligible(path) is eligible


def test_corpus_policy_rejects_symlinks(tmp_path: Path) -> None:
    target = tmp_path / "target.py"
    target.write_text("print('secret')")
    link = tmp_path / "linked.py"
    link.symlink_to(target)

    assert CorpusPolicy(tmp_path).is_eligible(link) is False


def test_python_chunking_preserves_symbols_and_lines(tmp_path: Path) -> None:
    path = tmp_path / "module.py"
    text = """import os

def first(value: str) -> str:
    return value.upper()

class Worker:
    def run(self) -> None:
        pass
"""

    chunks = chunk_file(path, text, relative_path="module.py", max_chars=200)

    assert [chunk.symbol for chunk in chunks] == ["first", "Worker"]
    assert chunks[0].start_line == 3
    assert chunks[0].end_line == 4
    assert chunks[1].start_line == 6
    assert "class Worker" in chunks[1].text


def test_markdown_chunking_uses_heading_sections(tmp_path: Path) -> None:
    path = tmp_path / "guide.md"
    text = "# Intro\nOne\n\n## Setup\nTwo\n\n## Usage\nThree\n"

    chunks = chunk_file(path, text, relative_path="guide.md", max_chars=200)

    assert [chunk.symbol for chunk in chunks] == ["Intro", "Setup", "Usage"]
    assert [chunk.start_line for chunk in chunks] == [1, 4, 7]


def test_chunk_ids_are_deterministic_and_content_sensitive(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"

    first = chunk_file(path, "alpha\nbeta\n", relative_path="notes.txt")
    repeated = chunk_file(path, "alpha\nbeta\n", relative_path="notes.txt")
    changed = chunk_file(path, "alpha\ngamma\n", relative_path="notes.txt")

    assert [chunk.chunk_id for chunk in first] == [chunk.chunk_id for chunk in repeated]
    assert [chunk.chunk_id for chunk in first] != [chunk.chunk_id for chunk in changed]


def test_incremental_sync_adds_updates_and_deletes(git_repo: Path) -> None:
    source = git_repo / "module.py"
    readme = git_repo / "README.md"
    source.write_text("def first():\n    return 1\n")
    readme.write_text("# Readme\nInitial\n")
    _git(git_repo, "add", "module.py", "README.md")
    _git(git_repo, "commit", "-qm", "initial")

    vectors = FakeVectorStore()
    manifest = IndexManifest(git_repo / "index.sqlite")
    indexer = RepositoryIndexer(
        repo_root=git_repo,
        policy=CorpusPolicy(git_repo),
        embedder=FakeEmbedder(),
        vector_store=vectors,
        manifest=manifest,
    )

    initial = indexer.sync()
    assert initial.added_files == 2
    assert initial.updated_files == 0
    assert initial.deleted_files == 0
    old_source_ids = manifest.get("module.py").chunk_ids

    source.write_text("def second():\n    return 2\n")
    readme.unlink()
    updated = indexer.sync()

    assert updated.added_files == 0
    assert updated.updated_files == 1
    assert updated.deleted_files == 1
    assert manifest.get("README.md") is None
    assert manifest.get("module.py").chunk_ids != old_source_ids
    assert not set(old_source_ids) & vectors.records.keys()


def test_full_sync_removes_orphaned_vectors(git_repo: Path) -> None:
    source = git_repo / "module.py"
    source.write_text("def first():\n    return 1\n")
    _git(git_repo, "add", "module.py")
    _git(git_repo, "commit", "-qm", "initial")

    vectors = FakeVectorStore()
    manifest = IndexManifest(git_repo / "index.sqlite")
    indexer = RepositoryIndexer(
        repo_root=git_repo,
        policy=CorpusPolicy(git_repo),
        embedder=FakeEmbedder(),
        vector_store=vectors,
        manifest=manifest,
    )
    indexer.sync()
    vectors.records["orphan"] = ("stale", [0.0], {})

    report = indexer.sync(full=True)

    assert report.rebuilt is True
    assert "orphan" not in vectors.records
