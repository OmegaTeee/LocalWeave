"""Fail-closed corpus selection and incremental repository indexing."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .chunking import Chunk, chunk_file


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class VectorStore(Protocol):
    def upsert(
        self,
        ids: list[str],
        documents: list[str],
        embeddings: list[list[float]],
        metadatas: list[dict[str, object]],
    ) -> None: ...

    def delete(self, ids: list[str]) -> None: ...

    def clear(self) -> None: ...


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    path: str
    content_hash: str
    chunk_ids: list[str]


@dataclass(frozen=True, slots=True)
class SyncReport:
    added_files: int = 0
    updated_files: int = 0
    deleted_files: int = 0
    indexed_chunks: int = 0
    rebuilt: bool = False


class CorpusPolicy:
    """Allowlist text source while explicitly denying local credentials."""

    _suffixes = {
        ".py",
        ".md",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".sh",
        ".zsh",
        ".txt",
    }
    _blocked_dirs = {
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".cache",
        ".pytest_cache",
        "data",
        "logs",
    }
    _blocked_paths = {
        "app/configs/api-keys.json",
        ".mcp.local.json",
    }

    def __init__(self, repo_root: Path, max_file_bytes: int = 1_048_576) -> None:
        self.repo_root = repo_root.resolve()
        self.max_file_bytes = max_file_bytes

    def is_eligible(self, path: Path) -> bool:
        if path.is_symlink() or not path.is_file():
            return False
        try:
            relative = path.absolute().relative_to(self.repo_root)
        except ValueError:
            return False
        relative_text = relative.as_posix()
        if relative_text in self._blocked_paths:
            return False
        if any(part in self._blocked_dirs for part in relative.parts):
            return False
        if path.name == ".env.example":
            return path.stat().st_size <= self.max_file_bytes
        if path.name.startswith(".env") or path.name.endswith(".local.json"):
            return False
        if path.suffix.lower() not in self._suffixes:
            return False
        return path.stat().st_size <= self.max_file_bytes


class IndexManifest:
    """SQLite manifest mapping files to the vector chunks they own."""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        with self._connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS indexed_files (
                    path TEXT PRIMARY KEY,
                    content_hash TEXT NOT NULL,
                    chunk_ids TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def get(self, path: str) -> ManifestEntry | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT path, content_hash, chunk_ids "
                "FROM indexed_files WHERE path = ?",
                (path,),
            ).fetchone()
        if row is None:
            return None
        return ManifestEntry(row[0], row[1], json.loads(row[2]))

    def all(self) -> dict[str, ManifestEntry]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT path, content_hash, chunk_ids FROM indexed_files"
            ).fetchall()
        return {
            row[0]: ManifestEntry(row[0], row[1], json.loads(row[2])) for row in rows
        }

    def put(self, entry: ManifestEntry) -> None:
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO indexed_files(path, content_hash, chunk_ids, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    content_hash = excluded.content_hash,
                    chunk_ids = excluded.chunk_ids,
                    updated_at = excluded.updated_at
                """,
                (
                    entry.path,
                    entry.content_hash,
                    json.dumps(entry.chunk_ids),
                    time.time(),
                ),
            )

    def delete(self, path: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM indexed_files WHERE path = ?", (path,))

    def clear(self) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM indexed_files")


class RepositoryIndexer:
    """Synchronize eligible tracked files into a vector store."""

    def __init__(
        self,
        *,
        repo_root: Path,
        policy: CorpusPolicy,
        embedder: Embedder,
        vector_store: VectorStore,
        manifest: IndexManifest,
        chunk_chars: int = 4_000,
        chunk_overlap_lines: int = 10,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.policy = policy
        self.embedder = embedder
        self.vector_store = vector_store
        self.manifest = manifest
        self.chunk_chars = chunk_chars
        self.chunk_overlap_lines = chunk_overlap_lines

    def _tracked_paths(self) -> dict[str, Path]:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=self.repo_root,
            check=True,
            capture_output=True,
        )
        paths: dict[str, Path] = {}
        for raw in result.stdout.split(b"\0"):
            if not raw:
                continue
            relative = raw.decode("utf-8", errors="surrogateescape")
            path = self.repo_root / relative
            if self.policy.is_eligible(path):
                paths[relative] = path
        return paths

    def _prepare(self, relative: str, path: Path) -> tuple[str, list[Chunk]]:
        content = path.read_bytes()
        content_hash = hashlib.sha256(content).hexdigest()
        text = content.decode("utf-8")
        chunks = chunk_file(
            path,
            text,
            relative_path=relative,
            max_chars=self.chunk_chars,
            overlap_lines=self.chunk_overlap_lines,
        )
        return content_hash, chunks

    def sync(self, *, full: bool = False) -> SyncReport:
        tracked = self._tracked_paths()
        previous = self.manifest.all()
        if full:
            self.vector_store.clear()
            self.manifest.clear()
            previous = {}

        added = updated = deleted = indexed_chunks = 0
        for relative in sorted(set(previous) - set(tracked)):
            self.vector_store.delete(previous[relative].chunk_ids)
            self.manifest.delete(relative)
            deleted += 1

        for relative, path in sorted(tracked.items()):
            content_hash, chunks = self._prepare(relative, path)
            old = previous.get(relative)
            if old and old.content_hash == content_hash:
                continue
            embeddings = self.embedder.embed([chunk.text for chunk in chunks])
            metadatas: list[dict[str, object]] = [
                dict(chunk.metadata()) for chunk in chunks
            ]
            self.vector_store.upsert(
                [chunk.chunk_id for chunk in chunks],
                [chunk.text for chunk in chunks],
                embeddings,
                metadatas,
            )
            if old:
                current_ids = {chunk.chunk_id for chunk in chunks}
                stale_ids = list(set(old.chunk_ids) - current_ids)
                if stale_ids:
                    self.vector_store.delete(stale_ids)
                updated += 1
            else:
                added += 1
            self.manifest.put(
                ManifestEntry(relative, content_hash, [c.chunk_id for c in chunks])
            )
            indexed_chunks += len(chunks)

        return SyncReport(added, updated, deleted, indexed_chunks, full)
