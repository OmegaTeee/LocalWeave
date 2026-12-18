"""Configuration for the independently packaged RAG subsystem."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class RagSettings(BaseSettings):
    """Runtime settings resolved from ``RAG_*`` environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="RAG_",
        case_sensitive=False,
        extra="ignore",
    )

    repo_root: Path = Field(default_factory=Path.cwd)
    data_dir: Path = Field(default_factory=lambda: Path.home() / ".localweave" / "rag")
    localweave_url: str = "http://127.0.0.1:9100/v1"
    localweave_token: str = ""
    ornith_model: str = "ornith-1.5-9b"
    embedding_model: str = "Qwen/Qwen3-Embedding-0.6B"
    reranker_model: str = "Qwen/Qwen3-Reranker-0.6B"
    device: str = "auto"
    max_file_bytes: int = 1_048_576
    chunk_chars: int = 4_000
    chunk_overlap_lines: int = 10
    retrieval_candidates: int = 20
    rerank_top_k: int = 5
    max_input_tokens: int = 6_144
    max_output_tokens: int = 2_048
    sync_ttl_seconds: float = 5.0
    lms_bin: Path = Field(
        default_factory=lambda: Path.home() / ".lmstudio" / "bin" / "lms"
    )
    ornith_model_key: str = "ornith-1.5-9b-uncensored-i1"
    ornith_skip_lms_load: bool = False
    ornith_context_length: int = 8_192
    ornith_parallel: int = 2
    ornith_gpu: float = 0.75
    model_load_timeout: float = 300.0

    @property
    def chroma_dir(self) -> Path:
        return self.data_dir / "chroma"

    @property
    def manifest_path(self) -> Path:
        return self.data_dir / "index.sqlite"

    @property
    def proposals_dir(self) -> Path:
        return self.data_dir / "proposals"
