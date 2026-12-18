"""Lazy local adapters for Qwen embeddings and passage reranking."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .retrieval import VectorCandidate


def select_device(requested: str = "auto", *, torch_module: Any | None = None) -> str:
    """Resolve CUDA, then Apple MPS, then CPU for local model execution."""

    if requested != "auto":
        if requested not in {"cuda", "mps", "cpu"}:
            raise ValueError(f"Unsupported RAG device: {requested}")
        return requested
    torch_lib = torch_module
    if torch_lib is None:
        import torch

        torch_lib = torch
    if torch_lib.cuda.is_available():
        return "cuda"
    if torch_lib.backends.mps.is_available():
        return "mps"
    return "cpu"


class SentenceTransformerEmbedder:
    """Lazy Qwen embedding adapter returning normalized Python vectors."""

    def __init__(
        self,
        model_name: str,
        *,
        device: str = "auto",
        model_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.model_name = model_name
        self.requested_device = device
        self._model_factory = model_factory
        self._model: Any | None = None

    def _get_model(self) -> Any:
        if self._model is not None:
            return self._model
        factory = self._model_factory
        if factory is None:
            from sentence_transformers import SentenceTransformer

            factory = SentenceTransformer
        device = self.requested_device
        if device == "auto":
            device = select_device()
        self._model = factory(self.model_name, device=device)
        return self._model

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        values = self._get_model().encode(
            texts,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        if hasattr(values, "tolist"):
            values = values.tolist()
        return [[float(item) for item in vector] for vector in values]


class QwenReranker:
    """Qwen3 causal-LM reranker with an injectable scorer for tests."""

    _prefix = (
        "<|im_start|>system\nJudge whether the Document meets the Query "
        'requirements. Answer only "yes" or "no".<|im_end|>\n'
        "<|im_start|>user\n"
    )
    _suffix = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"

    def __init__(
        self,
        model_name: str,
        *,
        device: str = "auto",
        max_length: int = 2_048,
        score_fn: Callable[[str, list[str]], list[float]] | None = None,
    ) -> None:
        self.model_name = model_name
        self.requested_device = device
        self.max_length = max_length
        self._score_fn = score_fn
        self._tokenizer: Any | None = None
        self._model: Any | None = None
        self._torch: Any | None = None

    def _load(self) -> None:
        if self._model is not None:
            return
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        device = select_device(self.requested_device, torch_module=torch)
        dtype = torch.float32 if device == "cpu" else torch.float16
        tokenizer = AutoTokenizer.from_pretrained(
            self.model_name,
            padding_side="left",
        )
        try:
            model = AutoModelForCausalLM.from_pretrained(
                self.model_name,
                torch_dtype=dtype,
            ).to(device)
        except RuntimeError:
            if device != "mps":
                raise
            device = "cpu"
            model = AutoModelForCausalLM.from_pretrained(
                self.model_name,
                torch_dtype=torch.float32,
            ).to(device)
        self._tokenizer = tokenizer
        self._model = model.eval()
        self._torch = torch

    def _score(self, query: str, documents: list[str]) -> list[float]:
        self._load()
        tokenizer = self._tokenizer
        model = self._model
        torch = self._torch
        assert tokenizer is not None
        assert model is not None
        assert torch is not None
        true_id = tokenizer.convert_tokens_to_ids("yes")
        false_id = tokenizer.convert_tokens_to_ids("no")
        pairs = [
            f"{self._prefix}<Query>: {query}\n<Document>: {document}{self._suffix}"
            for document in documents
        ]
        inputs = tokenizer(
            pairs,
            padding=True,
            truncation=True,
            max_length=self.max_length,
            return_tensors="pt",
        )
        inputs = {key: value.to(model.device) for key, value in inputs.items()}
        with torch.no_grad():
            logits = model(**inputs).logits[:, -1, :]
            scores = torch.stack([logits[:, false_id], logits[:, true_id]], dim=1)
            probabilities = torch.nn.functional.softmax(scores, dim=1)[:, 1]
        return [float(value) for value in probabilities.cpu().tolist()]

    def rerank(
        self,
        query: str,
        candidates: list[VectorCandidate],
        top_k: int,
    ) -> list[tuple[VectorCandidate, float]]:
        if not candidates:
            return []
        documents = [candidate.text for candidate in candidates]
        score_fn = self._score_fn or self._score
        scores = score_fn(query, documents)
        if len(scores) != len(candidates):
            raise ValueError("Reranker returned a score count mismatch")
        ranked = sorted(
            zip(candidates, scores, strict=True),
            key=lambda item: item[1],
            reverse=True,
        )
        return ranked[: max(1, min(top_k, len(ranked)))]
