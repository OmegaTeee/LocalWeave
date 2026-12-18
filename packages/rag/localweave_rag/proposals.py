"""Stored Ornith patch proposals and digest-gated application."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4


class PatchValidationError(RuntimeError):
    """A stable, fail-closed patch validation failure."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class Proposal:
    proposal_id: str
    base_commit: str
    digest: str
    summary: str
    files: list[str]
    patch: str
    tests: list[str]
    citations: list[str]
    created_at: str

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["id"] = data.pop("proposal_id")
        return data


@dataclass(frozen=True, slots=True)
class ApplyResult:
    proposal_id: str
    files: list[str]
    digest: str


_DIFF_HEADER = re.compile(r"^diff --git a/(.+) b/(.+)$")


def _safe_diff_path(raw: str) -> str:
    path = PurePosixPath(raw)
    if path.is_absolute():
        raise PatchValidationError("ABSOLUTE_PATH", raw)
    if ".." in path.parts:
        raise PatchValidationError("PATH_TRAVERSAL", raw)
    if not path.parts or path.parts[0] != "rag":
        raise PatchValidationError("PATH_OUTSIDE_RAG", raw)
    return path.as_posix()


def _reject_symlinks(repo_root: Path, relative: str) -> None:
    current = repo_root
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            raise PatchValidationError("SYMLINK_TARGET", relative)


def _validate_metadata_path(raw: str, repo_root: Path) -> str | None:
    value = raw.split("\t", 1)[0]
    if value == "/dev/null":
        return None
    if value.startswith(("a/", "b/")):
        value = value[2:]
    path = _safe_diff_path(value)
    _reject_symlinks(repo_root, path)
    return path


def validate_patch(patch: str, repo_root: Path) -> list[str]:
    """Validate one text-only unified diff and return its affected paths."""

    if "\0" in patch:
        raise PatchValidationError("MALFORMED_PATCH", "NUL byte in patch")
    if "GIT binary patch" in patch or "Binary files " in patch:
        raise PatchValidationError("BINARY_PATCH", "Binary patches are forbidden")
    files: list[str] = []
    for line in patch.splitlines():
        match = _DIFF_HEADER.match(line)
        metadata_paths: list[str | None] = []
        if match:
            metadata_paths.extend(
                [
                    _validate_metadata_path(match.group(1), repo_root),
                    _validate_metadata_path(match.group(2), repo_root),
                ]
            )
        elif line.startswith(("--- ", "+++ ")):
            metadata_paths.append(_validate_metadata_path(line[4:], repo_root))
        elif line.startswith(("rename from ", "rename to ")) or line.startswith(
            ("copy from ", "copy to ")
        ):
            metadata_paths.append(
                _validate_metadata_path(line.split(" ", 2)[2], repo_root)
            )
        for path in metadata_paths:
            if path is None:
                continue
            _reject_symlinks(repo_root, path)
            if path not in files:
                files.append(path)
    if not files:
        raise PatchValidationError(
            "MALFORMED_PATCH",
            "No valid 'diff --git a/... b/...' header found",
        )
    return files


def _git(repo_root: Path, *args: str, input_text: str | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        input=input_text,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise PatchValidationError("GIT_COMMAND_FAILED", detail)
    return result.stdout.strip()


def proposal_digest(base_commit: str, patch: str) -> str:
    return hashlib.sha256(f"{base_commit}\0{patch}".encode()).hexdigest()


class ProposalStore:
    """Atomic JSON proposal records outside the repository."""

    def __init__(self, directory: Path, repo_root: Path) -> None:
        self.directory = directory
        self.repo_root = repo_root.resolve()
        directory.mkdir(parents=True, exist_ok=True)

    def create(
        self,
        *,
        summary: str,
        patch: str,
        tests: list[str],
        citations: list[str],
    ) -> Proposal:
        files = validate_patch(patch, self.repo_root)
        base_commit = _git(self.repo_root, "rev-parse", "HEAD")
        digest = proposal_digest(base_commit, patch)
        proposal = Proposal(
            proposal_id=uuid4().hex[:16],
            base_commit=base_commit,
            digest=digest,
            summary=summary,
            files=files,
            patch=patch,
            tests=tests,
            citations=citations,
            created_at=datetime.now(UTC).isoformat(),
        )
        fd, temporary = tempfile.mkstemp(prefix="proposal-", dir=self.directory)
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(proposal.to_dict(), handle, indent=2)
                handle.write("\n")
            os.replace(temporary, self.directory / f"{proposal.proposal_id}.json")
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return proposal

    def load(self, proposal_id: str) -> Proposal:
        if not re.fullmatch(r"[a-f0-9]{16}", proposal_id):
            raise PatchValidationError("INVALID_PROPOSAL_ID", proposal_id)
        path = self.directory / f"{proposal_id}.json"
        if not path.is_file():
            raise PatchValidationError("PROPOSAL_NOT_FOUND", proposal_id)
        data = json.loads(path.read_text())
        data["proposal_id"] = data.pop("id")
        return Proposal(**data)


def apply_proposal(
    store: ProposalStore,
    proposal_id: str,
    supplied_digest: str,
    repo_root: Path,
) -> ApplyResult:
    """Apply an approved proposal to the worktree without committing it."""

    proposal = store.load(proposal_id)
    expected = proposal_digest(proposal.base_commit, proposal.patch)
    if supplied_digest != proposal.digest or expected != proposal.digest:
        raise PatchValidationError("DIGEST_MISMATCH", proposal_id)
    current = _git(repo_root, "rev-parse", "HEAD")
    if current != proposal.base_commit:
        raise PatchValidationError(
            "STALE_BASE",
            f"proposal={proposal.base_commit[:12]} current={current[:12]}",
        )
    files = validate_patch(proposal.patch, repo_root)
    for relative in files:
        if _git(repo_root, "status", "--porcelain", "--", relative):
            raise PatchValidationError("DIRTY_TARGET", relative)
    _git(
        repo_root,
        "apply",
        "--check",
        "--whitespace=error-all",
        input_text=proposal.patch,
    )
    _git(repo_root, "apply", "--whitespace=error-all", input_text=proposal.patch)
    return ApplyResult(proposal.proposal_id, files, proposal.digest)
