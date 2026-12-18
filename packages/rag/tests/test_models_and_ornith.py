from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from localweave_rag.models import (
    QwenReranker,
    SentenceTransformerEmbedder,
    select_device,
)
from localweave_rag.ornith import OrnithClient, OrnithLoader, RagDependencyError
from localweave_rag.retrieval import (
    RetrievalService,
    SearchHit,
    VectorCandidate,
    pack_context,
)


class FakeTorch:
    class cuda:
        @staticmethod
        def is_available() -> bool:
            return False

    class backends:
        class mps:
            @staticmethod
            def is_available() -> bool:
                return True


def test_select_device_prefers_mps_after_cuda() -> None:
    assert select_device("auto", torch_module=FakeTorch) == "mps"
    assert select_device("cpu", torch_module=FakeTorch) == "cpu"


def test_embedder_normalizes_and_returns_plain_lists() -> None:
    calls: dict[str, Any] = {}

    class FakeModel:
        def encode(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
            calls.update(kwargs)
            return [[1.0, 2.0] for _ in texts]

    embedder = SentenceTransformerEmbedder(
        "Qwen/Qwen3-Embedding-0.6B",
        device="mps",
        model_factory=lambda _name, **_kwargs: FakeModel(),
    )

    assert embedder.embed(["one", "two"]) == [[1.0, 2.0], [1.0, 2.0]]
    assert calls["normalize_embeddings"] is True


def test_reranker_orders_candidates_and_bounds_top_k() -> None:
    candidates = [
        VectorCandidate("a", "alpha", {"path": "a.py"}, 0.9),
        VectorCandidate("b", "beta", {"path": "b.py"}, 0.8),
        VectorCandidate("c", "gamma", {"path": "c.py"}, 0.7),
    ]
    reranker = QwenReranker(
        "Qwen/Qwen3-Reranker-0.6B",
        score_fn=lambda _query, docs: [0.1, 0.9, 0.3][: len(docs)],
    )

    ranked = reranker.rerank("query", candidates, top_k=2)

    assert [item.chunk_id for item, _score in ranked] == ["b", "c"]
    assert ranked[0][1] == pytest.approx(0.9)


def test_retrieval_search_embeds_queries_and_reranks() -> None:
    class FakeEmbedder:
        def embed(self, texts: list[str]) -> list[list[float]]:
            assert texts == ["find worker"]
            return [[0.1, 0.2]]

    class FakeStore:
        def query(self, embedding: list[float], n_results: int):
            assert embedding == [0.1, 0.2]
            assert n_results == 20
            return [
                VectorCandidate(
                    "worker",
                    "class Worker: pass",
                    {"path": "app/worker.py", "start_line": 4, "end_line": 4},
                    0.8,
                )
            ]

    reranker = QwenReranker("test", score_fn=lambda _query, _docs: [0.95])
    service = RetrievalService(FakeEmbedder(), FakeStore(), reranker)

    hits = service.search("find worker")

    assert hits == [
        SearchHit(
            chunk_id="worker",
            path="app/worker.py",
            start_line=4,
            end_line=4,
            symbol=None,
            score=0.95,
            text="class Worker: pass",
        )
    ]


def test_pack_context_stops_at_token_budget_and_keeps_citations() -> None:
    hits = [
        SearchHit("a", "a.py", 1, 3, "first", 0.9, "a" * 120),
        SearchHit("b", "b.py", 5, 8, None, 0.8, "b" * 120),
    ]

    packed = pack_context(
        hits, max_tokens=45, token_counter=lambda text: len(text) // 4
    )

    assert "a.py:1-3" in packed.text
    assert "b.py:5-8" not in packed.text
    assert packed.citations == ["a.py:1-3"]


class FakeLmsRunner:
    def __init__(self, initially_loaded: bool = False) -> None:
        self.loaded = initially_loaded
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append(args)
        if args[1:3] == ["server", "start"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[1:3] == ["ps", "--json"]:
            payload = [{"identifier": "ornith-1.5-9b"}] if self.loaded else []
            return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")
        if args[1] == "load":
            self.loaded = True
            return subprocess.CompletedProcess(args, 0, "loaded", "")
        raise AssertionError(args)


def test_loader_is_idempotent_and_uses_approved_lms_arguments(tmp_path: Path) -> None:
    runner = FakeLmsRunner()
    lms = tmp_path / "lms"
    lms.touch(mode=0o755)
    loader = OrnithLoader(lms_bin=lms, lock_path=tmp_path / "load.lock", runner=runner)

    assert loader.ensure_loaded() is True
    assert loader.ensure_loaded() is False
    load_call = next(call for call in runner.calls if call[1] == "load")
    assert load_call == [
        str(lms),
        "load",
        "ornith-1.5-9b-uncensored-i1",
        "--yes",
        "--identifier",
        "ornith-1.5-9b",
        "--context-length",
        "8192",
        "--parallel",
        "2",
        "--gpu",
        "0.75",
    ]


def test_loader_returns_stable_dependency_error_when_lms_missing(
    tmp_path: Path,
) -> None:
    loader = OrnithLoader(
        lms_bin=tmp_path / "missing-lms",
        lock_path=tmp_path / "load.lock",
    )

    with pytest.raises(RagDependencyError, match="LMS_NOT_FOUND"):
        loader.ensure_loaded()


@pytest.mark.asyncio
async def test_ornith_client_routes_through_localweave_with_auth() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Grounded answer"}}]},
        )

    transport = httpx.MockTransport(handler)
    loader = type("Loader", (), {"ensure_loaded": lambda self: False})()
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = OrnithClient(
            base_url="http://127.0.0.1:9100/v1",
            token="rag-token",
            loader=loader,
            http_client=http_client,
        )
        answer = await client.ask("What changed?", "[a.py:1-2]\ncontext")

    assert answer == "Grounded answer"
    assert requests[0].url == httpx.URL("http://127.0.0.1:9100/v1/chat/completions")
    assert requests[0].headers["authorization"] == "Bearer rag-token"
    payload = json.loads(requests[0].content)
    assert payload["model"] == "ornith-1.5-9b"
    assert payload["temperature"] == 0.1
    assert payload["max_tokens"] == 2048


@pytest.mark.asyncio
async def test_ornith_proposal_requests_strict_json_schema() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        content = json.dumps(
            {
                "summary": "Update loader",
                "patch": "diff --git a/rag/a.py b/rag/a.py\n",
                "tests": ["pytest rag/tests"],
            }
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    loader = type("Loader", (), {"ensure_loaded": lambda self: False})()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = OrnithClient(
            base_url="http://127.0.0.1:9100/v1",
            token="rag-token",
            loader=loader,
            http_client=http_client,
        )
        proposal = await client.propose("Improve loader", "context")

    assert proposal["summary"] == "Update loader"
    schema = captured["response_format"]["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"summary", "patch", "tests"}
