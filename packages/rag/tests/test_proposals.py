from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from localweave_rag.proposals import (
    PatchValidationError,
    ProposalStore,
    apply_proposal,
    validate_patch,
)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


@pytest.fixture
def proposal_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "rag-tests@example.invalid")
    _git(tmp_path, "config", "user.name", "RAG Tests")
    package = tmp_path / "rag"
    package.mkdir()
    (package / "module.py").write_text("value = 1\n")
    _git(tmp_path, "add", "rag/module.py")
    _git(tmp_path, "commit", "-qm", "initial")
    return tmp_path


VALID_PATCH = """diff --git a/rag/module.py b/rag/module.py
--- a/rag/module.py
+++ b/rag/module.py
@@ -1 +1 @@
-value = 1
+value = 2
"""


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        (
            "diff --git a/app/main.py b/app/main.py\n"
            "--- a/app/main.py\n"
            "+++ b/app/main.py\n",
            "PATH_OUTSIDE_RAG",
        ),
        (
            "diff --git a/rag/../app/main.py b/rag/../app/main.py\n",
            "PATH_TRAVERSAL",
        ),
        (
            "diff --git a/rag/a.py b/rag/a.py\n--- a/rag/a.py\n+++ b/app/main.py\n",
            "PATH_OUTSIDE_RAG",
        ),
        (
            "diff --git a/rag/a.py b/rag/a.py\n"
            "rename from rag/a.py\n"
            "rename to app/main.py\n",
            "PATH_OUTSIDE_RAG",
        ),
        ("diff --git a/rag/a.bin b/rag/a.bin\nGIT binary patch\n", "BINARY_PATCH"),
        ("not a unified diff", "MALFORMED_PATCH"),
    ],
)
def test_validate_patch_rejects_unsafe_shapes(
    proposal_repo: Path, patch: str, code: str
) -> None:
    with pytest.raises(PatchValidationError) as error:
        validate_patch(patch, proposal_repo)

    assert error.value.code == code


def test_validate_patch_rejects_symlink_targets(proposal_repo: Path) -> None:
    (proposal_repo / "rag" / "linked.py").symlink_to("module.py")
    patch = """diff --git a/rag/linked.py b/rag/linked.py
--- a/rag/linked.py
+++ b/rag/linked.py
@@ -1 +1 @@
-value = 1
+value = 2
"""

    with pytest.raises(PatchValidationError) as error:
        validate_patch(patch, proposal_repo)

    assert error.value.code == "SYMLINK_TARGET"


def test_apply_proposal_requires_matching_digest(proposal_repo: Path) -> None:
    store = ProposalStore(proposal_repo / ".proposals", proposal_repo)
    proposal = store.create(
        summary="Update module",
        patch=VALID_PATCH,
        tests=["pytest rag/tests"],
        citations=["rag/module.py:1-1"],
    )

    with pytest.raises(PatchValidationError) as error:
        apply_proposal(store, proposal.proposal_id, "wrong", proposal_repo)

    assert error.value.code == "DIGEST_MISMATCH"


def test_apply_proposal_rejects_stale_base(proposal_repo: Path) -> None:
    store = ProposalStore(proposal_repo / ".proposals", proposal_repo)
    proposal = store.create(
        summary="Update module",
        patch=VALID_PATCH,
        tests=[],
        citations=[],
    )
    (proposal_repo / "other.txt").write_text("new\n")
    _git(proposal_repo, "add", "other.txt")
    _git(proposal_repo, "commit", "-qm", "advance")

    with pytest.raises(PatchValidationError) as error:
        apply_proposal(store, proposal.proposal_id, proposal.digest, proposal_repo)

    assert error.value.code == "STALE_BASE"


def test_apply_proposal_rejects_dirty_targets(proposal_repo: Path) -> None:
    store = ProposalStore(proposal_repo / ".proposals", proposal_repo)
    proposal = store.create(
        summary="Update module",
        patch=VALID_PATCH,
        tests=[],
        citations=[],
    )
    (proposal_repo / "rag" / "module.py").write_text("dirty = True\n")

    with pytest.raises(PatchValidationError) as error:
        apply_proposal(store, proposal.proposal_id, proposal.digest, proposal_repo)

    assert error.value.code == "DIRTY_TARGET"


def test_digest_gated_apply_changes_worktree_without_committing(
    proposal_repo: Path,
) -> None:
    store = ProposalStore(proposal_repo / ".proposals", proposal_repo)
    proposal = store.create(
        summary="Update module",
        patch=VALID_PATCH,
        tests=["pytest rag/tests"],
        citations=["rag/module.py:1-1"],
    )

    result = apply_proposal(
        store,
        proposal.proposal_id,
        proposal.digest,
        proposal_repo,
    )

    assert result.files == ["rag/module.py"]
    assert (proposal_repo / "rag" / "module.py").read_text() == "value = 2\n"
    assert _git(proposal_repo, "rev-list", "--count", "HEAD") == "1"
