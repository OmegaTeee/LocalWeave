"""Unit tests for dashboard server actions wired through AppContainer."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from localweave.config import Settings
from localweave.main import create_app


def _make_app(tmp_path: Path):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "enhancement-rules.json").write_text('{"default": {}, "clients": {}}')
    (cfg_dir / "api-keys.json").write_text('{"keys": {}}')
    (cfg_dir / "mcp-servers.json").write_text('{"servers": {}}')
    settings = Settings(config_dir=str(cfg_dir), data_dir=str(tmp_path / "data"))
    app = create_app(settings=settings)
    mock_registry = MagicMock()
    mock_registry._servers = {"context7": object(), "memory": object(), "duckduckgo": object()}
    mock_registry.get_process_info.return_value = None
    app.state.container.registry = mock_registry
    return app


def test_restart_server_action_calls_supervisor_and_audits(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    mock_supervisor = MagicMock()
    mock_supervisor.restart_server = AsyncMock()
    app.state.container.supervisor = mock_supervisor

    with patch("localweave.main.audit_admin_action") as mock_audit:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/dashboard/actions/restart/context7")

    assert resp.status_code == 200
    mock_supervisor.restart_server.assert_awaited_once_with("context7")
    assert [c.kwargs["status"] for c in mock_audit.call_args_list] == [
        "initiated",
        "success",
    ]


def test_start_and_stop_server_actions_call_supervisor(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    mock_supervisor = MagicMock()
    mock_supervisor.start_server = AsyncMock()
    mock_supervisor.stop_server = AsyncMock()
    app.state.container.supervisor = mock_supervisor

    client = TestClient(app, raise_server_exceptions=False)
    assert client.post("/dashboard/actions/start/memory").status_code == 200
    assert client.post("/dashboard/actions/stop/memory").status_code == 200
    mock_supervisor.start_server.assert_awaited_once_with("memory")
    mock_supervisor.stop_server.assert_awaited_once_with("memory")


def test_server_action_audits_failure_on_error(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    mock_supervisor = MagicMock()
    mock_supervisor.stop_server = AsyncMock(side_effect=RuntimeError("process not running"))
    app.state.container.supervisor = mock_supervisor

    with patch("localweave.main.audit_admin_action") as mock_audit:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/dashboard/actions/stop/duckduckgo")

    assert resp.status_code == 500
    calls = mock_audit.call_args_list
    assert [c.kwargs["status"] for c in calls] == ["initiated", "failed"]
    assert "process not running" in calls[1].kwargs["error"]
