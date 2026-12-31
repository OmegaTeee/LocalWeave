"""Answer retries in packages/ornith-harness/harness.py."""

import importlib.util
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parents[2] / "packages/ornith-harness/harness.py"


@pytest.fixture
def harness():
    spec = importlib.util.spec_from_file_location("ornith_harness", HARNESS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _script(harness, monkeypatch, *replies):
    """Feed (content, finish_reason) replies or exceptions; record token limits."""
    limits = []
    queue = list(replies)

    def fake(method, url, payload=None, timeout=60, headers=None):
        limits.append(payload["max_tokens"])
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        content, finish = reply
        return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}

    monkeypatch.setattr(harness, "http_json", fake)
    return limits


def test_complete_answer_needs_one_call(harness, monkeypatch):
    limits = _script(harness, monkeypatch, ("done", "stop"))
    assert harness.synthesize("q", 4000) == ("done", False)
    assert limits == [4000]


@pytest.mark.parametrize("bad", [("", "length"), (None, "stop"), ("par", "length")])
@pytest.mark.parametrize("limit", [700, 4000, 10000])
def test_unusable_answer_retries_with_more_room(harness, monkeypatch, bad, limit):
    limits = _script(harness, monkeypatch, bad, ("full", "stop"))
    assert harness.synthesize("q", limit) == ("full", False)
    assert limits[1] > limits[0]


@pytest.mark.parametrize("second", [("", "length"), OSError("down")])
def test_partial_answer_kept_when_retry_is_worse(harness, monkeypatch, second):
    _script(harness, monkeypatch, ("par", "length"), second)
    assert harness.synthesize("q", 4000) == ("par", True)


def test_failed_call_is_retried_once(harness, monkeypatch):
    _script(harness, monkeypatch, OSError("blip"), ("ok", "stop"))
    assert harness.synthesize("q", 4000) == ("ok", False)
    _script(harness, monkeypatch, OSError("a"), OSError("b"))
    with pytest.raises(OSError, match="b"):
        harness.synthesize("q", 4000)
