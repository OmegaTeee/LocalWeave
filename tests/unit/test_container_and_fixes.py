"""Unit tests for refactored AppContainer, Settings, RulesStore, and bug fixes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from localweave.config import EnhancementRulesStore, Settings
from localweave.container import AppContainer
from localweave.main import create_app
from localweave.memory.mcp_client import MemoryMCPClient
from localweave.memory.router import create_memory_router


def test_settings_resolves_config_dir(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "my-configs"
    data_dir = tmp_path / "my-data"
    settings = Settings(config_dir=str(cfg_dir), data_dir=str(data_dir))

    assert settings.mcp_servers_config == str(cfg_dir / "mcp-servers.json")
    assert settings.enhancement_rules_config == str(cfg_dir / "enhancement-rules.json")
    assert settings.api_keys_config == str(cfg_dir / "api-keys.json")
    assert settings.cloud_models_config == str(cfg_dir / "cloud-models.json")
    assert settings.cache_db_path == str(data_dir / "cache.db")


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["qwen3-coder", {"model": "qwen3-coder"}])
async def test_enhancement_rules_store_merges_profiles(
    tmp_path: Path, profile: str | dict[str, str]
) -> None:
    rules_file = tmp_path / "enhancement-rules.json"
    rules_file.write_text(
        json.dumps(
            {
                "model_profiles": {"coder": profile},
                "default": {
                    "privacy_level": "local_only",
                    "tool_profile": {"disclosure": "full", "tier1_servers": []},
                },
                "clients": {
                    "vscode": {
                        "model_profile": "coder",
                        "tool_profile": {
                            "disclosure": "progressive",
                            "tier1_servers": ["memory", "context7"],
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    store = EnhancementRulesStore(rules_file)
    tool_profile = await store.get_tool_profile("vscode")
    model_profile = await store.get_model_profile("vscode")

    assert tool_profile == {
        "client": "vscode",
        "disclosure": "progressive",
        "tier1_servers": ["memory", "context7"],
    }
    assert model_profile == {
        "client": "vscode",
        "model_profile": "coder",
        "model": "qwen3-coder",
    }


def test_create_app_attaches_container(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    (cfg_dir / "enhancement-rules.json").write_text('{"default": {}, "clients": {}}')
    (cfg_dir / "api-keys.json").write_text('{"keys": {}}')
    (cfg_dir / "mcp-servers.json").write_text('{"servers": {}}')

    settings = Settings(config_dir=str(cfg_dir), data_dir=str(tmp_path / "data"))
    app = create_app(settings=settings)

    assert isinstance(app, FastAPI)
    assert isinstance(app.state.container, AppContainer)
    assert app.state.container.settings is settings


@pytest.mark.asyncio
async def test_memory_mcp_client_in_process_dispatch() -> None:
    supervisor = AsyncMock()
    supervisor.send.return_value = {"result": {"nodes": [{"name": "fact-1"}]}}

    client = MemoryMCPClient(
        base_url="http://127.0.0.1:9999",
        supervisor_getter=lambda: supervisor,
    )
    nodes = await client.search_facts("fact")

    assert nodes == [{"name": "fact-1"}]
    supervisor.send.assert_awaited_once_with(
        "memory",
        "tools/call",
        {"name": "search_nodes", "arguments": {"query": "fact"}},
    )


def test_summarize_session_uses_enhancement_result() -> None:
    @dataclass
    class FakeResult:
        enhanced: str

    storage = AsyncMock()
    storage.get_session.return_value = {"id": "sess-1", "client_id": "test"}
    storage.get_facts.return_value = [{"fact": "User prefers pytest."}]

    enhancement = AsyncMock()
    enhancement.enhance.return_value = FakeResult(enhanced="Summary: pytest preferred.")

    app = FastAPI()
    app.include_router(
        create_memory_router(
            get_storage=lambda: storage,
            get_mcp_client=lambda: None,
            get_enhancement_service=lambda: enhancement,
        )
    )

    client = TestClient(app)
    resp = client.post("/sessions/sess-1/summarize")

    assert resp.status_code == 200
    assert resp.json() == {
        "session_id": "sess-1",
        "summary": "Summary: pytest preferred.",
    }
    enhancement.enhance.assert_awaited_once()
