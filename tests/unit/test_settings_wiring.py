"""Settings that are parsed must actually take effect (or not exist)."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from localweave.config import Settings
from localweave.main import create_app, run


def _settings(tmp_path: Path, **overrides) -> Settings:
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "enhancement-rules.json").write_text('{"default": {}, "clients": {}}')
    (cfg_dir / "api-keys.json").write_text('{"keys": {}}')
    (cfg_dir / "mcp-servers.json").write_text('{"servers": {}}')
    return Settings(
        config_dir=str(cfg_dir), data_dir=str(tmp_path / "data"), **overrides
    )


# --- LOG_LEVEL ---------------------------------------------------------------


def test_log_level_is_normalised_and_validated(tmp_path) -> None:
    assert Settings(data_dir=str(tmp_path), log_level="DEBUG").log_level == "debug"
    with pytest.raises(ValidationError):
        Settings(data_dir=str(tmp_path), log_level="loud")


def test_create_app_applies_log_level(tmp_path) -> None:
    root = logging.getLogger()
    before = root.level
    try:
        create_app(settings=_settings(tmp_path, log_level="warning"))
        assert root.level == logging.WARNING
    finally:
        root.setLevel(before)


def test_run_passes_log_level_to_uvicorn(tmp_path) -> None:
    cfg = _settings(tmp_path, log_level="debug")
    with (
        patch("localweave.main.get_settings", return_value=cfg),
        patch("uvicorn.run") as uv_run,
    ):
        run()
    assert uv_run.call_args.kwargs["log_level"] == "debug"


# --- CACHE_SIMILARITY_THRESHOLD (removed: no similarity matching exists) ----


def test_cache_similarity_threshold_setting_is_gone(tmp_path) -> None:
    assert "cache_similarity_threshold" not in Settings.model_fields


# --- MAX_ENHANCEMENT_BODY_SIZE ----------------------------------------------


def test_oversized_enhance_body_is_rejected(tmp_path) -> None:
    app = create_app(settings=_settings(tmp_path, max_enhancement_body_size=100))
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.post("/llm/enhance", content=b"x" * 101)

    assert resp.status_code == 413


def test_oversized_chunked_enhance_body_is_rejected(tmp_path) -> None:
    app = create_app(settings=_settings(tmp_path, max_enhancement_body_size=100))
    client = TestClient(app, raise_server_exceptions=False)

    def chunks():
        for _ in range(5):
            yield b"x" * 30

    resp = client.post("/llm/enhance", content=chunks())

    assert resp.status_code == 413


def test_body_limit_does_not_apply_outside_llm_routes(tmp_path) -> None:
    app = create_app(settings=_settings(tmp_path, max_enhancement_body_size=100))
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.post("/v1/chat/completions", content=b"x" * 500)

    assert resp.status_code != 413


def test_small_enhance_body_reaches_the_route(tmp_path) -> None:
    app = create_app(settings=_settings(tmp_path, max_enhancement_body_size=1000))
    client = TestClient(app, raise_server_exceptions=False)

    # Invalid JSON but under the limit: the route's own validation answers.
    resp = client.post(
        "/llm/enhance", content=b"{}", headers={"content-type": "application/json"}
    )

    assert resp.status_code not in (413,)


# --- CACHE_MAX_SIZE ----------------------------------------------------------


def test_enhancement_cache_uses_cache_max_size(tmp_path) -> None:
    from localweave.main import build_enhancement_service

    svc = build_enhancement_service(
        _settings(tmp_path, cache_max_size=123, cache_persistent=False)
    )

    assert svc._cache.max_size == 123


# --- Full lifespan smoke test ------------------------------------------------


def test_app_lifespan_starts_and_stops(tmp_path) -> None:
    """Startup wiring is otherwise untested; a NameError there kills the router."""
    app = create_app(settings=_settings(tmp_path, cache_persistent=False))

    with TestClient(app) as client:
        container = app.state.container
        assert container.enhancement_service is not None
        assert container.orchestrator_agent is not None
        assert client.get("/health").status_code == 200
