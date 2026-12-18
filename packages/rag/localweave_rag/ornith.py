"""On-demand LM Studio loading and LocalWeave-routed Ornith generation."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx


class RagDependencyError(RuntimeError):
    """Stable dependency failure returned to CLI and MCP callers."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class OrnithLoader:
    """Idempotently ensure the approved Ornith alias is loaded in LM Studio."""

    _thread_lock = threading.Lock()

    def __init__(
        self,
        *,
        lms_bin: Path,
        lock_path: Path,
        model_key: str = "ornith-1.5-9b-uncensored-i1",
        identifier: str = "ornith-1.5-9b",
        context_length: int = 8_192,
        parallel: int = 2,
        gpu: float = 0.75,
        timeout: float = 300.0,
        skip_load: bool = False,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        self.lms_bin = lms_bin
        self.lock_path = lock_path
        self.model_key = model_key
        self.identifier = identifier
        self.context_length = context_length
        self.parallel = parallel
        self.gpu = gpu
        self.timeout = timeout
        self.skip_load = skip_load
        self.runner = runner

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        result = self.runner(
            args,
            check=False,
            capture_output=True,
            text=True,
            timeout=self.timeout,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "unknown lms error").strip()
            raise RagDependencyError("LMS_COMMAND_FAILED", detail)
        return result

    def _loaded(self) -> bool:
        result = self._run([str(self.lms_bin), "ps", "--json"])
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RagDependencyError("LMS_INVALID_RESPONSE", str(exc)) from exc
        models = payload.get("models", []) if isinstance(payload, dict) else payload
        return any(model.get("identifier") == self.identifier for model in models)

    def ensure_loaded(self) -> bool:
        """Return True when this call loaded Ornith, False when already loaded."""

        if self.skip_load:
            # Backend autoloads the model on request (e.g. llama.cpp router
            # via the LocalWeave proxy); nothing to load locally.
            return False
        if not self.lms_bin.is_file() or not os.access(self.lms_bin, os.X_OK):
            raise RagDependencyError(
                "LMS_NOT_FOUND", f"No executable at {self.lms_bin}"
            )
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self._thread_lock, self.lock_path.open("a+") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            self._run([str(self.lms_bin), "server", "start"])
            if self._loaded():
                return False
            self._run(
                [
                    str(self.lms_bin),
                    "load",
                    self.model_key,
                    "--yes",
                    "--identifier",
                    self.identifier,
                    "--context-length",
                    str(self.context_length),
                    "--parallel",
                    str(self.parallel),
                    "--gpu",
                    str(self.gpu),
                ]
            )
            if not self._loaded():
                raise RagDependencyError(
                    "LMS_MODEL_UNAVAILABLE",
                    f"{self.identifier} was not visible after lms load",
                )
            return True


_PROPOSAL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "summary": {"type": "string", "minLength": 1},
        "patch": {"type": "string", "minLength": 1},
        "tests": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "maxItems": 10,
        },
    },
    "required": ["summary", "patch", "tests"],
}


class OrnithClient:
    """Authenticated client for Ornith generation through LocalWeave's proxy."""

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        loader: OrnithLoader,
        model: str = "ornith-1.5-9b",
        max_tokens: int = 2_048,
        timeout: float = 120.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.loader = loader
        self.model = model
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.http_client = http_client

    async def _complete(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: dict[str, Any] | None = None,
    ) -> str:
        if not self.token:
            raise RagDependencyError(
                "LOCALWEAVE_TOKEN_MISSING",
                "RAG_LOCALWEAVE_TOKEN is not configured",
            )
        await asyncio.to_thread(self.loader.ensure_loaded)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": self.max_tokens,
        }
        if response_format:
            payload["response_format"] = response_format
        headers = {"Authorization": f"Bearer {self.token}"}
        owns_client = self.http_client is None
        client = self.http_client or httpx.AsyncClient(timeout=self.timeout)
        try:
            response = await client.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
            return str(data["choices"][0]["message"]["content"])
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise RagDependencyError("ORNITH_REQUEST_FAILED", str(exc)) from exc
        finally:
            if owns_client:
                await client.aclose()

    async def ask(self, query: str, context: str) -> str:
        return await self._complete(
            [
                {
                    "role": "system",
                    "content": (
                        "Answer only from the supplied repository context. "
                        "Cite every factual claim using the provided path and line "
                        "ranges. Say when the context is insufficient."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Repository context:\n{context}\n\nQuestion: {query}",
                },
            ]
        )

    async def propose(self, request: str, context: str) -> dict[str, Any]:
        content = await self._complete(
            [
                {
                    "role": "system",
                    "content": (
                        "Propose a minimal unified Git patch for the request. "
                        "Every changed path must remain under rag/. Do not apply or "
                        "commit anything. Return the required JSON object only."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Repository context:\n{context}\n\nRequest: {request}",
                },
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "rag_patch_proposal",
                    "strict": True,
                    "schema": _PROPOSAL_SCHEMA,
                },
            },
        )
        try:
            result = json.loads(content)
        except json.JSONDecodeError as exc:
            raise RagDependencyError("ORNITH_INVALID_JSON", str(exc)) from exc
        if set(result) != {"summary", "patch", "tests"}:
            raise RagDependencyError(
                "ORNITH_INVALID_PROPOSAL",
                "Proposal fields did not match the required schema",
            )
        return result
