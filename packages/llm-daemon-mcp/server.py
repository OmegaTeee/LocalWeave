#!/usr/bin/env python3
"""LLM daemon MCP server.

Small-text transforms (rewrite, summarize, extract) backed by the resident
LFM2-1.2B-Tool daemon in the local llama.cpp router, plus a rules-first
request classifier with an LLM fallback (LFM2-8B distill, loaded on demand
by the router). Speaks MCP over stdio; stdout is protocol-only — all logging
goes to stderr.

Env:
  LLAMA_ROUTER_URL        Router base URL (default http://127.0.0.1:9180)
  LLAMA_DAEMON_MODEL      Transform model preset id
                          (default LFM2-1.2B-Tool-GGUF)
  LLAMA_CLASSIFIER_MODEL  Fallback classifier preset id
                          (default LFM2-8B-A1B-…DISTILL2-i1-GGUF)
"""

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx
from fastmcp import FastMCP

logger = logging.getLogger("llm-daemon-mcp")

ROUTES = ("coding", "search", "docs", "chat")

# Deterministic routing first: (route, regex, reason). First match wins.
_ROUTE_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "search",
        re.compile(r"\b(grep|search|find|locate|look\s*up|where\s+is)\b"),
        "keyword:search",
    ),
    (
        "docs",
        re.compile(
            r"\b(rewrite|rephrase|polish|document|readme|changelog|docstring|summar\w*)\b"
        ),
        "keyword:docs",
    ),
    (
        "coding",
        re.compile(
            r"\b(implement|refactor|debug|fix\s+(the\s+)?bug|add\s+(a\s+)?(feature|function|test)|write\s+(code|tests?))\b"
        ),
        "keyword:coding",
    ),
]


@dataclass(frozen=True)
class Settings:
    router_url: str = "http://127.0.0.1:9180"
    daemon_model: str = "daemon"
    classifier_model: str = "lfm2"
    timeout_seconds: float = 60.0

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            router_url=os.environ.get(
                "LLAMA_ROUTER_URL", "http://127.0.0.1:9180"
            ).rstrip("/"),
            daemon_model=os.environ.get("LLAMA_DAEMON_MODEL", "daemon"),
            classifier_model=os.environ.get(
                "LLAMA_CLASSIFIER_MODEL", cls.classifier_model
            ),
            timeout_seconds=float(os.environ.get("LLAMA_DAEMON_TIMEOUT", "60")),
        )


settings = Settings.from_env()
mcp = FastMCP("llm-daemon")


async def _chat(
    model: str,
    system: str,
    user: str,
    max_tokens: int,
    response_format: dict[str, Any] | None = None,
) -> str:
    """One chat completion against the router; returns message content."""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.2,
        "max_tokens": max_tokens,
    }
    if response_format is not None:
        payload["response_format"] = response_format
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(settings.timeout_seconds, connect=5.0)
        ) as client:
            resp = await client.post(
                f"{settings.router_url}/v1/chat/completions", json=payload
            )
            resp.raise_for_status()
            data = resp.json()
    except httpx.ConnectError as exc:
        raise RuntimeError(
            f"llama.cpp router unreachable at {settings.router_url} "
            f"(is com.localweave.llama-router running?): {exc}"
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"router returned HTTP {exc.response.status_code} for model {model}"
        ) from exc
    return (data["choices"][0]["message"].get("content") or "").strip()


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = re.sub(r"```(?:json)?|```", "", text).strip()
    obj, _ = json.JSONDecoder().raw_decode(cleaned)
    if not isinstance(obj, dict):
        raise ValueError("model reply is not a JSON object")
    return obj


@mcp.tool()
async def rewrite_text(text: str, style: str = "professional") -> str:
    """Rewrite text in a given style, returning only the rewritten text.

    Styles: professional (default), concise, formal, friendly, technical.
    Backed by the resident LFM2-1.2B-Tool daemon — near-instant for
    sentence/paragraph-sized inputs.
    """
    system = "You rewrite text. Reply with only the rewritten text, nothing else."
    user = (
        f"Rewrite the following text in a {style} style, preserving its "
        f"meaning. Reply with only the rewritten text:\n\n{text}"
    )
    return await _chat(settings.daemon_model, system, user, max_tokens=800)


@mcp.tool()
async def summarize_text(text: str, max_sentences: int = 3) -> str:
    """Summarize text in at most max_sentences sentences (1-10)."""
    n = max(1, min(10, max_sentences))
    system = (
        f"You summarize text in at most {n} sentences. Reply with only the summary."
    )
    return await _chat(settings.daemon_model, system, text, max_tokens=800)


@mcp.tool()
async def extract_fields(text: str, fields: list[str]) -> dict[str, Any]:
    """Extract structured fields from text as a JSON object.

    Asks the daemon model for exactly the requested keys (null when a
    field is absent). Returns {"_unparsed": raw} if the model reply is
    not a JSON object.
    """
    system = (
        "You extract structured data. Reply with ONLY a JSON object with "
        f"exactly these keys: {', '.join(fields)}. Use null for missing "
        "values. No other text."
    )
    # Prefer grammar-constrained output (router honors JSON schema for the
    # daemon model — verified 2026-12-13); fall back to plain prompting if
    # the constrained request fails or returns unparseable output.
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            f: {"type": ["string", "number", "boolean", "null"]} for f in fields
        },
        "required": list(fields),
        "additionalProperties": False,
    }
    attempts: list[dict[str, Any] | None] = [
        {"type": "json_schema", "json_schema": {"name": "extract", "schema": schema}},
        None,
    ]
    raw = ""
    for response_format in attempts:
        try:
            raw = await _chat(
                settings.daemon_model,
                system,
                text,
                max_tokens=800,
                response_format=response_format,
            )
            return _parse_json_object(raw)
        except (ValueError, json.JSONDecodeError, RuntimeError) as exc:
            logger.warning(
                "extract_fields: attempt with response_format=%s failed: %s",
                "schema" if response_format else "plain",
                exc,
            )
    return {"_unparsed": raw}


@mcp.tool()
async def classify_route(text: str) -> dict[str, Any]:
    """Classify a request into coding | search | docs | chat.

    Deterministic keyword rules run first (source="rules"); only unmatched
    text escalates to the classifier LLM (source="llm"), which the router
    loads on demand.
    """
    for route, pattern, reason in _ROUTE_RULES:
        if pattern.search(text):
            return {"route": route, "reason": reason, "source": "rules"}
    system = (
        "You are a request router. Reply with ONLY JSON: "
        '{"route": "<coding|search|docs|chat>", "reason": "<short>"}. '
        "Example: user asked 'find TODO comments in scripts/' -> "
        '{"route": "search", "reason": "locate TODO markers"}'
    )
    raw = await _chat(settings.classifier_model, system, text, max_tokens=200)
    try:
        obj = _parse_json_object(raw)
        route = obj.get("route")
        if route in ROUTES:
            return {
                "route": route,
                "reason": str(obj.get("reason", ""))[:120],
                "source": "llm",
            }
    except (ValueError, json.JSONDecodeError):
        logger.warning("classify_route: unparseable reply: %r", raw[:200])
    return {"route": "chat", "reason": "llm fallback failed", "source": "default"}


@mcp.tool()
async def daemon_status() -> dict[str, Any]:
    """Report router URL/models and whether each is loaded."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{settings.router_url}/models")
            resp.raise_for_status()
            entries = resp.json().get("data", [])
    except httpx.HTTPError as exc:
        return {
            "router_url": settings.router_url,
            "reachable": False,
            "error": str(exc),
        }
    by_id = {e.get("id"): e for e in entries}
    for entry in entries:
        for alias in entry.get("aliases") or []:
            by_id.setdefault(alias, entry)

    def _status(model: str) -> str:
        entry = by_id.get(model) or {}
        return (entry.get("status") or {}).get("value", "not-listed")

    return {
        "router_url": settings.router_url,
        "reachable": True,
        "daemon_model": settings.daemon_model,
        "daemon_status": _status(settings.daemon_model),
        "classifier_model": settings.classifier_model,
        "classifier_status": _status(settings.classifier_model),
        "total_models": len(entries),
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, stream=__import__("sys").stderr)
    mcp.run(transport="stdio")
