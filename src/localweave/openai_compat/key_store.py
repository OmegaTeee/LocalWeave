"""Create, replace and revoke client API keys in ``api-keys.json``.

Only a SHA-256 hash of each new key is stored. That is enough because the keys
are 256 random bits; slow password hashes exist to protect guessable secrets.
Error messages never quote file contents, which may hold plain-text keys.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from localweave.openai_compat.models import ApiKeyConfig

HASH_PREFIX = "sha256:"
_CLIENT_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


class KeyStoreError(Exception):
    """A key change was refused. Nothing was saved."""


@dataclass(frozen=True)
class KeyInfo:
    """What may be shown about a key. Never includes the key or its hash."""

    client_name: str
    enhance: bool
    description: str
    created_at: str | None
    stored: Literal["hashed", "plain"]


def generate_key() -> str:
    """Return a new random client key."""
    return f"lw_{secrets.token_urlsafe(32)}"


def hash_key(token: str) -> str:
    """Return the name a key is stored under."""
    return HASH_PREFIX + hashlib.sha256(token.encode()).hexdigest()


class KeyStore:
    """Reads and safely rewrites one ``api-keys.json`` file."""

    def __init__(self, path: Path):
        # Resolve symlinks so saving replaces the real file, not the link.
        self._path = Path(path).resolve()

    def list(self) -> list[KeyInfo]:
        """Describe every key, in file order."""
        infos = []
        for name, entry in self._read()["keys"].items():
            config = ApiKeyConfig(**entry)
            infos.append(
                KeyInfo(
                    client_name=config.client_name,
                    enhance=config.enhance,
                    description=config.description,
                    created_at=config.created_at,
                    stored="hashed" if name.startswith(HASH_PREFIX) else "plain",
                )
            )
        return infos

    def add(
        self, client_name: str, *, description: str = "", enhance: bool = True
    ) -> str:
        """Create a client and return its key. The key can't be read back later."""
        if not _CLIENT_NAME.fullmatch(client_name):
            raise KeyStoreError(
                "Client names use lowercase letters, digits, '.', '_' and '-', "
                "start with a letter or digit, and have at most 64 characters."
            )
        with self._change() as keys:
            if _names_for(keys, client_name):
                raise KeyStoreError(
                    f"{client_name} already has a key. Use rotate to replace it."
                )
            return _store_new_key(
                keys,
                {
                    "client_name": client_name,
                    "enhance": enhance,
                    "description": description,
                },
            )

    def rotate(self, client_name: str) -> str:
        """Replace a client's key, keep its settings, and return the new key."""
        with self._change() as keys:
            removed = _remove(keys, client_name)
            return _store_new_key(keys, removed[0])

    def revoke(self, client_name: str) -> None:
        """Remove every key that belongs to a client."""
        with self._change() as keys:
            _remove(keys, client_name)

    @contextmanager
    def _change(self) -> Iterator[dict[str, Any]]:
        """Lock the file, yield its keys, and save them if nothing was raised."""
        if not self._path.is_file():
            raise KeyStoreError(f"Key file not found: {self._path}")
        try:
            with open(f"{self._path}.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                data = self._read()
                yield data["keys"]
                self._save(data)
        except OSError as e:
            raise KeyStoreError(f"Can't update {self._path}: {e.strerror}") from None

    def _read(self) -> dict[str, Any]:
        try:
            data: dict[str, Any] = json.loads(self._path.read_text("utf-8"))
        except FileNotFoundError:
            raise KeyStoreError(f"Key file not found: {self._path}") from None
        except OSError as e:
            raise KeyStoreError(f"Can't read {self._path}: {e.strerror}") from None
        except ValueError:
            raise KeyStoreError(f"{self._path} is not valid JSON.") from None

        keys = data.get("keys") if isinstance(data, dict) else None
        if not isinstance(keys, dict):
            raise KeyStoreError(f'{self._path} has no "keys" object.')
        try:
            for entry in keys.values():
                ApiKeyConfig.model_validate(entry)
        except ValidationError:
            raise KeyStoreError(f"{self._path} has an invalid key entry.") from None
        return data

    def _save(self, data: dict[str, Any]) -> None:
        # mkstemp creates the file with mode 0600, and os.replace keeps it.
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".api-keys-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except BaseException:
            os.unlink(tmp)
            raise


def _names_for(keys: dict[str, Any], client_name: str) -> list[str]:
    return [name for name, e in keys.items() if e["client_name"] == client_name]


def _remove(keys: dict[str, Any], client_name: str) -> list[dict[str, Any]]:
    names = _names_for(keys, client_name)
    if not names:
        raise KeyStoreError(f"No key found for {client_name}.")
    return [keys.pop(name) for name in names]


def _store_new_key(keys: dict[str, Any], entry: dict[str, Any]) -> str:
    key = generate_key()
    created_at = datetime.now(UTC).isoformat(timespec="seconds")
    keys[hash_key(key)] = {**entry, "created_at": created_at}
    return key
