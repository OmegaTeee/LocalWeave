"""Client profile endpoints — read-only derived configuration per client."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from localweave.config.rules_store import EnhancementRulesStore
from localweave.config.settings import get_settings

logger = logging.getLogger(__name__)

_VALID_DISCLOSURE_MODES = frozenset({"full", "progressive"})


def _normalize_disclosure(raw: Any) -> str:
    """Lowercase, strip, and clamp disclosure to {full, progressive}."""
    value = str(raw).lower().strip() if raw is not None else ""
    return value if value in _VALID_DISCLOSURE_MODES else "full"


class ToolProfileResponse(BaseModel):
    client: str
    disclosure: str = Field(default="full", description="full|progressive")
    tier1_servers: list[str] = Field(default_factory=list)
    source: str = Field(
        default="default",
        description="default (no override in config) | client_override",
    )


class ModelProfileResponse(BaseModel):
    client: str
    model_profile: str | None = Field(
        default=None,
        description="Profile name from the client's `model_profile` field, or null.",
    )
    resolved_model: str = Field(
        description="The actual model id resolved after profile & default fallback.",
    )
    source: str = Field(
        default="default",
        description="default | client_override | profile_missing",
    )


def create_clients_router(
    rules_path: Path | None = None,
    get_rules_store: Any = None,
) -> APIRouter:
    """Build the /clients sub-router."""
    router = APIRouter(tags=["clients"])

    async def _load_rules() -> dict[str, Any]:
        store = get_rules_store() if get_rules_store else None
        if store is None:
            path = rules_path or Path(get_settings().enhancement_rules_config)
            store = EnhancementRulesStore(path)
        if not store.rules_path.exists():
            raise HTTPException(
                status_code=503,
                detail=f"Enhancement rules not found: {store.rules_path}",
            )
        data = await store.load()
        if not data:
            raise HTTPException(
                status_code=503, detail="Enhancement rules invalid or empty"
            )
        return data

    def _merged_client_rule(rules: dict[str, Any], client: str) -> dict[str, Any]:
        default_rule = rules.get("default", {})
        if not isinstance(default_rule, dict):
            default_rule = {}
        clients = rules.get("clients", {})
        if not isinstance(clients, dict):
            clients = {}
        override = clients.get(client, {})
        if not isinstance(override, dict):
            override = {}
        return {**default_rule, **override}

    @router.get("/clients/{name}/tool-profile", response_model=ToolProfileResponse)
    async def get_tool_profile(name: str) -> ToolProfileResponse:
        rules = await _load_rules()
        merged = _merged_client_rule(rules, name)
        tp = merged.get("tool_profile")
        if not isinstance(tp, dict):
            return ToolProfileResponse(
                client=name,
                disclosure="full",
                tier1_servers=[],
                source="default",
            )
        disclosure = _normalize_disclosure(tp.get("disclosure"))
        raw_tier1 = tp.get("tier1_servers", [])
        if not isinstance(raw_tier1, list):
            raw_tier1 = []
        tier1 = [str(s).strip() for s in raw_tier1 if s]
        tier1 = [s for s in tier1 if s]
        return ToolProfileResponse(
            client=name,
            disclosure=disclosure,
            tier1_servers=tier1,
            source="client_override",
        )

    @router.get("/clients/{name}/model-profile", response_model=ModelProfileResponse)
    async def get_model_profile(name: str) -> ModelProfileResponse:
        rules = await _load_rules()
        merged = _merged_client_rule(rules, name)
        profiles = rules.get("model_profiles", {})
        if not isinstance(profiles, dict):
            profiles = {}

        base_model = (
            merged.get("model")
            or (rules.get("default") or {}).get("model")
            or get_settings().llm_model
            or "unknown"
        )
        requested = merged.get("model_profile")

        if isinstance(requested, str) and requested and requested in profiles:
            info = profiles.get(requested)
            resolved = (
                info.get("model")
                if isinstance(info, dict)
                else (info if isinstance(info, str) else None)
            )
            if resolved:
                return ModelProfileResponse(
                    client=name,
                    model_profile=requested,
                    resolved_model=str(resolved),
                    source="client_override",
                )

        if isinstance(requested, str) and requested:
            return ModelProfileResponse(
                client=name,
                model_profile=requested,
                resolved_model=str(base_model),
                source="profile_missing",
            )

        client_section = rules.get("clients", {})
        client_section = client_section if isinstance(client_section, dict) else {}
        client_rule = client_section.get(name, {})
        client_rule = client_rule if isinstance(client_rule, dict) else {}
        source = "client_override" if "model" in client_rule else "default"

        return ModelProfileResponse(
            client=name,
            model_profile=None,
            resolved_model=str(base_model),
            source=source,
        )

    return router
