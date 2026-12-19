"""Browser origins must be restricted: CORS allow-list + Origin guard.

CORS alone only hides responses; a "simple" cross-site POST still executes.
The Origin guard rejects state-changing requests from foreign web pages.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from localweave.config import Settings
from localweave.main import allowed_origins, create_app


def _make_app(tmp_path: Path, **overrides):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "enhancement-rules.json").write_text('{"default": {}, "clients": {}}')
    (cfg_dir / "api-keys.json").write_text('{"keys": {}}')
    (cfg_dir / "mcp-servers.json").write_text('{"servers": {}}')
    settings = Settings(
        config_dir=str(cfg_dir), data_dir=str(tmp_path / "data"), **overrides
    )
    app = create_app(settings=settings)
    registry = MagicMock()
    registry._servers = {"context7": object()}
    registry.get_process_info.return_value = None
    app.state.container.registry = registry
    supervisor = MagicMock()
    supervisor.restart_server = AsyncMock()
    app.state.container.supervisor = supervisor
    return app, supervisor


RESTART = "/dashboard/actions/restart/context7"


def test_default_allowed_origins_are_loopback_on_configured_port(tmp_path) -> None:
    origins = allowed_origins(Settings(data_dir=str(tmp_path), port=9123))
    assert origins == [
        "http://127.0.0.1:9123",
        "http://localhost:9123",
        "http://[::1]:9123",
    ]


def test_extra_origins_from_setting(tmp_path) -> None:
    origins = allowed_origins(
        Settings(
            data_dir=str(tmp_path),
            cors_origins=" http://127.0.0.1:8188 , http://example.test ,",
        )
    )
    assert "http://127.0.0.1:8188" in origins
    assert "http://example.test" in origins
    assert "" not in origins


def test_foreign_origin_post_is_rejected_and_has_no_side_effect(tmp_path) -> None:
    app, supervisor = _make_app(tmp_path)
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.post(RESTART, headers={"Origin": "https://evil.example"})

    assert resp.status_code == 403
    supervisor.restart_server.assert_not_awaited()


def test_null_origin_is_rejected(tmp_path) -> None:
    app, supervisor = _make_app(tmp_path)
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.post(RESTART, headers={"Origin": "null"})

    assert resp.status_code == 403
    supervisor.restart_server.assert_not_awaited()


def test_dashboard_same_origin_post_is_allowed(tmp_path) -> None:
    app, supervisor = _make_app(tmp_path)
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.post(RESTART, headers={"Origin": "http://127.0.0.1:9100"})

    assert resp.status_code == 200
    supervisor.restart_server.assert_awaited_once_with("context7")


def test_non_browser_client_without_origin_is_allowed(tmp_path) -> None:
    app, supervisor = _make_app(tmp_path)
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.post(RESTART)

    assert resp.status_code == 200
    supervisor.restart_server.assert_awaited_once()


def test_cors_header_only_for_allowed_origin(tmp_path) -> None:
    app, _ = _make_app(tmp_path)
    client = TestClient(app, raise_server_exceptions=False)

    ok = client.get("/", headers={"Origin": "http://localhost:9100"}, follow_redirects=False)
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:9100"

    bad = client.get("/", headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert bad.status_code == 403
    assert "access-control-allow-origin" not in bad.headers


def test_configured_extra_origin_passes_preflight(tmp_path) -> None:
    app, _ = _make_app(tmp_path, cors_origins="http://127.0.0.1:8188")
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.options(
        "/v1/models",
        headers={
            "Origin": "http://127.0.0.1:8188",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "http://127.0.0.1:8188"
