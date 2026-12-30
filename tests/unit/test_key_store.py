"""Unit tests for the client key store. All keys here are made up."""

from __future__ import annotations

import json
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from localweave.openai_compat.key_store import KeyStore, KeyStoreError, hash_key


@pytest.fixture
def path(tmp_path):
    p = tmp_path / "api-keys.json"
    p.write_text(
        json.dumps(
            {
                "keys": {
                    "old-secret": {
                        "client_name": "old-app",
                        "enhance": False,
                        "description": "Old",
                        "note": "keep me",
                    },
                    "other-secret": {"client_name": "other"},
                }
            }
        )
    )
    return p


def entries(path):
    return json.loads(path.read_text())["keys"]


def test_add_stores_only_the_hash(path):
    key = KeyStore(path).add("my-app", description="My app")
    assert key.startswith("lw_") and len(key) == 46
    assert key not in path.read_text()
    entry = entries(path)[hash_key(key)]
    assert entry["client_name"] == "my-app" and entry["enhance"] is True
    assert datetime.fromisoformat(entry["created_at"]).tzinfo is not None


def test_rotate_keeps_settings_and_drops_old_key(path):
    key = KeyStore(path).rotate("old-app")
    assert "old-secret" not in path.read_text()
    entry = entries(path)[hash_key(key)]
    assert (entry["enhance"], entry["description"], entry["note"]) == (
        False,
        "Old",
        "keep me",
    )


def test_revoke_removes_only_that_client(path):
    KeyStore(path).revoke("old-app")
    assert list(entries(path)) == ["other-secret"]


def test_client_listed_twice(path):
    data = {"keys": {"a": {"client_name": "twin"}, "b": {"client_name": "twin"}}}
    path.write_text(json.dumps(data))
    KeyStore(path).rotate("twin")
    assert len(entries(path)) == 1
    path.write_text(json.dumps(data))
    KeyStore(path).revoke("twin")
    assert entries(path) == {}


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s.add("old-app"),
        lambda s: s.add("Bad Name"),
        lambda s: s.add("trailing-newline\n"),
        lambda s: s.add(""),
        lambda s: s.rotate("missing"),
        lambda s: s.revoke("missing"),
    ],
)
def test_refused_changes_leave_file_alone(path, change):
    before = path.read_bytes()
    with pytest.raises(KeyStoreError):
        change(KeyStore(path))
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "text", ["{broken", "[]", '{"keys": []}', '{"keys": {"s3cret": {}}}']
)
def test_invalid_file_is_left_alone(path, text):
    path.write_text(text)
    with pytest.raises(KeyStoreError) as err:
        KeyStore(path).add("my-app")
    assert path.read_text() == text and "s3cret" not in str(err.value)


def test_missing_file_is_not_created(tmp_path):
    with pytest.raises(KeyStoreError):
        KeyStore(tmp_path / "api-keys.json").add("my-app")
    assert not (tmp_path / "api-keys.json").exists()


def test_saved_file_is_private(path):
    path.chmod(0o644)
    KeyStore(path).add("my-app")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_symlinked_file_stays_a_symlink(path, tmp_path):
    link = tmp_path / "link.json"
    link.symlink_to(path)
    key = KeyStore(link).add("my-app")
    assert link.is_symlink() and hash_key(key) in entries(path)


def test_simultaneous_adds_lose_nothing(path):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: KeyStore(path).add(f"app-{i}"), range(20)))
    assert len(entries(path)) == 22


def test_list_reports_storage_without_keys(path):
    KeyStore(path).add("my-app")
    infos = {i.client_name: i for i in KeyStore(path).list()}
    assert infos["old-app"].stored == "plain" and infos["my-app"].stored == "hashed"
    assert "old-secret" not in repr(infos) and "sha256:" not in repr(infos)
