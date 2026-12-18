"""Language-aware, deterministic repository chunking."""

from __future__ import annotations

import ast
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Chunk:
    """One indexable repository excerpt with stable citation metadata."""

    chunk_id: str
    path: str
    start_line: int
    end_line: int
    symbol: str | None
    text: str

    def metadata(self) -> dict[str, str | int]:
        result: dict[str, str | int] = {
            "path": self.path,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }
        if self.symbol:
            result["symbol"] = self.symbol
        return result


def _make_chunk(
    relative_path: str,
    start_line: int,
    end_line: int,
    text: str,
    symbol: str | None,
) -> Chunk:
    payload = f"{relative_path}\0{start_line}\0{end_line}\0{text}".encode()
    chunk_id = hashlib.sha256(payload).hexdigest()
    return Chunk(chunk_id, relative_path, start_line, end_line, symbol, text)


def _window(
    lines: list[str],
    relative_path: str,
    start_index: int,
    end_index: int,
    symbol: str | None,
    max_chars: int,
    overlap_lines: int,
) -> list[Chunk]:
    chunks: list[Chunk] = []
    cursor = start_index
    while cursor < end_index:
        stop = cursor
        size = 0
        while stop < end_index:
            next_size = size + len(lines[stop])
            if stop > cursor and next_size > max_chars:
                break
            size = next_size
            stop += 1
        text = "".join(lines[cursor:stop]).rstrip()
        if text:
            chunks.append(
                _make_chunk(
                    relative_path,
                    cursor + 1,
                    stop,
                    text,
                    symbol,
                )
            )
        if stop >= end_index:
            break
        cursor = max(cursor + 1, stop - overlap_lines)
    return chunks


def _python_chunks(
    lines: list[str], relative_path: str, max_chars: int, overlap_lines: int
) -> list[Chunk]:
    try:
        tree = ast.parse("".join(lines))
    except SyntaxError:
        return []
    chunks: list[Chunk] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        start = max(0, node.lineno - 1)
        end = node.end_lineno or node.lineno
        chunks.extend(
            _window(
                lines,
                relative_path,
                start,
                end,
                node.name,
                max_chars,
                overlap_lines,
            )
        )
    return chunks


_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def _markdown_chunks(
    lines: list[str], relative_path: str, max_chars: int, overlap_lines: int
) -> list[Chunk]:
    headings = [
        (index, match.group(2))
        for index, line in enumerate(lines)
        if (match := _HEADING.match(line.rstrip("\n")))
    ]
    if not headings:
        return []
    chunks: list[Chunk] = []
    for position, (start, title) in enumerate(headings):
        end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
        chunks.extend(
            _window(
                lines,
                relative_path,
                start,
                end,
                title,
                max_chars,
                overlap_lines,
            )
        )
    return chunks


def _json_chunks(text: str, relative_path: str) -> list[Chunk]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []
    chunks: list[Chunk] = []
    for key, value in data.items():
        body = json.dumps({key: value}, indent=2, ensure_ascii=False)
        line = text[: text.find(f'"{key}"')].count("\n") + 1
        chunks.append(
            _make_chunk(relative_path, line, line + body.count("\n"), body, key)
        )
    return chunks


def chunk_file(
    path: Path,
    text: str,
    *,
    relative_path: str,
    max_chars: int = 4_000,
    overlap_lines: int = 10,
) -> list[Chunk]:
    """Split one text file into deterministic, citation-ready chunks."""

    lines = text.splitlines(keepends=True)
    suffix = path.suffix.lower()
    chunks: list[Chunk] = []
    if suffix == ".py":
        chunks = _python_chunks(lines, relative_path, max_chars, overlap_lines)
    elif suffix == ".md":
        chunks = _markdown_chunks(lines, relative_path, max_chars, overlap_lines)
    elif suffix == ".json":
        chunks = _json_chunks(text, relative_path)
    if chunks:
        return chunks
    return _window(
        lines,
        relative_path,
        0,
        len(lines),
        None,
        max_chars,
        overlap_lines,
    )
