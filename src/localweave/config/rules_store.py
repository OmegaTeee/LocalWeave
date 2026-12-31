"""Unified loader and merger for enhancement-rules.json."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class EnhancementRulesStore:
    """Thread-safe, mtime-cached repository for enhancement rules and client profiles."""

    def __init__(self, rules_path: str | Path) -> None:
        self.rules_path = Path(rules_path)
        self._cached_mtime: float | None = None
        self._cached_data: dict[str, Any] = {}

    def load_sync(self) -> dict[str, Any]:
        """Load and cache rules from disk when the file changes."""
        if not self.rules_path.exists():
            return {}
        try:
            mtime = self.rules_path.stat().st_mtime
            if self._cached_mtime == mtime and self._cached_data:
                return self._cached_data
            raw = self.rules_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            if isinstance(data, dict):
                self._cached_data = data
                self._cached_mtime = mtime
                return data
        except Exception as exc:
            logger.warning("Failed to load rules from %s: %s", self.rules_path, exc)
        return self._cached_data

    async def load(self) -> dict[str, Any]:
        """Asynchronously load and cache rules from disk."""
        return await asyncio.to_thread(self.load_sync)

    async def get_client_rule(self, client_name: str) -> dict[str, Any]:
        """Return merged default + client-specific rule configuration."""
        data = await self.load()
        default_rule = dict(data.get("default") or {})
        client_rule = (data.get("clients") or {}).get(client_name) or {}
        return {**default_rule, **client_rule}

    async def get_tool_profile(self, client_name: str) -> dict[str, Any]:
        """Return resolved tool_profile for a client."""
        merged = await self.get_client_rule(client_name)
        profile = merged.get("tool_profile") or {}
        disclosure = profile.get("disclosure", "full")
        tier1 = profile.get("tier1_servers") or []
        return {
            "client": client_name,
            "disclosure": disclosure if disclosure in ("full", "progressive") else "full",
            "tier1_servers": list(tier1),
        }

    async def get_model_profile(
        self, client_name: str, fallback_model: str = "lfm2"
    ) -> dict[str, Any]:
        """Return resolved model_profile and model ID for a client."""
        data = await self.load()
        profiles = data.get("model_profiles") or {}
        merged = await self.get_client_rule(client_name)
        profile_name = merged.get("model_profile")
        model = profiles.get(profile_name) if profile_name else None
        if isinstance(model, dict):
            model = model.get("model")
        return {
            "client": client_name,
            "model_profile": profile_name,
            "model": model or fallback_model,
        }
