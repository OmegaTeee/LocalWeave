"""Unit tests for client key validation and reloading. All keys are made up."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from localweave.config import Settings
from localweave.main import create_app
from localweave.openai_compat.auth import ApiKeyManager, ApiKeysLoadError
from localweave.openai_compat.key_store import KeyStore, hash_key


@pytest.fixture
def path(tmp_path):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    (cfg_dir / "enhancement-rules.json").write_text('{"default": {}, "clients": {}}')
    (cfg_dir / "mcp-servers.json").write_text('{"servers": {}}')
    p = cfg_dir / "api-keys.json"
    p.write_text(json.dumps({"keys": {"old-secret": {"client_name": "old-app"}}}))
    return p


@pytest.fixture
def manager(path):
    m = ApiKeyManager(path)
    m.load()
    return m


@pytest.fixture
def client(path, tmp_path):
    settings = Settings(config_dir=str(path.parent), data_dir=str(tmp_path / "data"))
    return TestClient(create_app(settings=settings), raise_server_exceptions=False)


def test_plain_key_works_until_rotated(path, manager):
    assert manager.validate_token("old-secret").client_name == "old-app"
    key = KeyStore(path).rotate("old-app")
    manager.reload()
    assert manager.validate_token("old-secret") is None
    assert manager.validate_token(key).client_name == "old-app"


def test_stored_hash_is_not_a_key(path, manager):
    key = KeyStore(path).add("my-app")
    manager.reload()
    assert manager.validate_token(hash_key(key)) is None


@pytest.mark.parametrize(
    "break_file", [lambda p: p.write_text("{broken"), lambda p: p.unlink()]
)
def test_failed_reload_keeps_previous_keys(path, manager, break_file):
    break_file(path)
    with pytest.raises(ApiKeysLoadError):
        manager.reload()
    assert manager.validate_token("old-secret") is not None


def test_startup_survives_a_broken_file(path, caplog):
    path.write_text('{"keys": {"s3cret": {}}}')
    fresh = ApiKeyManager(path)
    fresh.load()
    assert fresh.key_count == 0
    assert "s3cret" not in caplog.text


def test_reload_endpoint(client, path):
    ok = client.post("/v1/api-keys/reload")
    assert ok.status_code == 200
    assert ok.json()["count"] == 1
    assert ok.json()["config_path"] == str(path.resolve())
    path.write_text('{"keys": {"s3cret": {}}}')
    for url in ("/v1/api-keys/reload", "/dashboard/actions/reload-api-keys"):
        failed = client.post(url)
        assert failed.status_code == 500 and "s3cret" not in failed.text


def test_failed_reload_is_audited(client, path):
    path.write_text("{broken")
    with patch("localweave.openai_compat.router.audit_event") as audit:
        failed = client.post("/v1/api-keys/reload")
    assert failed.json()["error"]["message"]
    assert audit.call_args.kwargs["status"] == "failed"
