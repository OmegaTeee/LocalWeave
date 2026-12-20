"""Context/output budgeting in packages/cli-coder-mcp/server.py."""

import importlib.util
from pathlib import Path

import pytest

SERVER = (
    Path(__file__).resolve().parents[2] / "packages" / "cli-coder-mcp" / "server.py"
)


@pytest.fixture(scope="module")
def srv():
    spec = importlib.util.spec_from_file_location("cli_coder_server", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fn(tool):
    return getattr(tool, "fn", tool)  # FastMCP may wrap tools


def test_ctx_from_entry_prefers_live_meta(srv):
    entry = {"meta": {"n_ctx": 131072}, "status": {"args": ["--ctx-size", "8192"]}}
    assert srv._ctx_from_entry(entry) == 131072


def test_ctx_from_entry_falls_back_to_preset_args(srv):
    entry = {"status": {"value": "unloaded", "args": ["--ctx-size", "32768"]}}
    assert srv._ctx_from_entry(entry) == 32768
    assert srv._ctx_from_entry({"status": {"args": []}}) is None


def test_input_cap_fits_daemon_ctx(srv):
    cap = srv._input_char_cap(8192, 800, srv.MAX_FILE_CHARS)
    tokens = srv._est_tokens(cap)
    assert tokens + 800 + srv.PROMPT_OVERHEAD_TOKENS <= 8192
    assert cap < srv.MAX_FILE_CHARS  # old 200k cap would overflow 8k ctx


def test_input_cap_respects_hard_cap(srv):
    assert srv._input_char_cap(262144, 800, 50_000) == 50_000


def test_reasoning_budget_only_for_ornith(srv):
    assert srv._reasoning_budget(srv.settings.ornith_model, 800) == (
        800 + srv.REASONING_ALLOWANCE
    )
    assert srv._reasoning_budget(srv.settings.daemon_model, 800) == 800


def test_model_timeout_scales_and_is_bounded(srv):
    small = srv._model_timeout(1_000, 800)
    big = srv._model_timeout(150_000, 4000)
    assert small >= srv.settings.timeout_seconds
    assert big > small
    assert srv._model_timeout(10**9, 10**6) == srv.settings.max_model_timeout_seconds


@pytest.mark.parametrize("n_ctx", [32768, 131072])
def test_draft_budget_fits_ctx_and_holds_full_rewrite(srv, n_ctx):
    max_in, max_tokens = srv._draft_budget(srv.DRAFT_INPUT_CHARS, n_ctx)
    in_tokens = srv._est_tokens(max_in)
    assert in_tokens + max_tokens + srv.PROMPT_OVERHEAD_TOKENS <= n_ctx
    # room for the whole rewritten doc plus thinking (old budget: flat 4000)
    assert max_tokens >= int(in_tokens * srv.DRAFT_OUTPUT_RATIO)


def test_draft_budget_small_doc_keeps_reasoning_headroom(srv):
    _max_in, max_tokens = srv._draft_budget(3_000, 131072)
    assert max_tokens >= srv.REASONING_ALLOWANCE + srv._est_tokens(3_000)


async def test_draft_refuses_doc_that_cannot_fit(srv, tmp_path, monkeypatch):
    (tmp_path / "big.md").write_text("x" * 50_000)

    async def ctx(_m):
        return 32768

    monkeypatch.setattr(srv, "_model_ctx", ctx)
    with pytest.raises(RuntimeError, match="one section at a time"):
        await _fn(srv.draft_doc_update)("big.md", "tighten", str(tmp_path))


@pytest.mark.parametrize(
    ("content", "finish", "complete"),
    [
        ("# Doc\nrevised", "stop", True),
        ("# Doc\nrev", "length", False),
        ("", "length", False),
    ],
)
async def test_draft_flags_cut_off_output(
    srv, tmp_path, monkeypatch, content, finish, complete
):
    (tmp_path / "doc.md").write_text("# Doc\noriginal\n")

    async def ctx(_m):
        return 131072

    async def chat_full(*_a, **_k):
        return content, finish

    async def run(*_a, **_k):
        return 0, "", ""

    monkeypatch.setattr(srv, "_model_ctx", ctx)
    monkeypatch.setattr(srv, "_chat_full", chat_full)
    monkeypatch.setattr(srv, "_run", run)
    monkeypatch.setattr(srv, "_audit", lambda *a, **k: None)
    out = await _fn(srv.draft_doc_update)("doc.md", "tighten", str(tmp_path))
    assert out["complete"] is complete
    assert out["finish_reason"] == finish
    assert ("INCOMPLETE" in out["note"]) is (not complete)
