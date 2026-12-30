"""Bearer token authentication for OpenAI-compatible API proxy."""

import json
import logging
from pathlib import Path

from localweave.openai_compat.key_store import HASH_PREFIX, hash_key
from localweave.openai_compat.models import ApiKeyConfig, ApiKeysRegistry

logger = logging.getLogger(__name__)


class ApiKeysLoadError(Exception):
    """The API key file is missing or invalid."""


class ApiKeyManager:
    """Manages API key validation and client resolution.

    Loads token-to-client mappings from a JSON config file.
    Each token maps to a client_name (used for enhancement rule lookup)
    and an enhance flag (controls whether the enhancement pipeline runs).
    """

    def __init__(self, config_path: Path | str | None = None):
        self._registry = ApiKeysRegistry()
        self._config_path = Path(config_path) if config_path else None

    @property
    def config_path(self) -> Path | None:
        """The key file in use, with symlinks resolved."""
        return self._config_path.resolve() if self._config_path else None

    def load(self) -> None:
        """Load API keys at startup. A bad file is logged, not raised."""
        try:
            self.reload()
        except ApiKeysLoadError as e:
            logger.warning(
                "%s OpenAI-compatible proxy will reject all requests", e
            )

    def reload(self) -> None:
        """Reload API keys from the config file.

        Raises ApiKeysLoadError if that fails. The previous keys stay active,
        so a typo in the file doesn't lock every client out.
        """
        if not self._config_path or not self._config_path.exists():
            raise ApiKeysLoadError(f"API key file not found: {self._config_path}.")
        try:
            with open(self._config_path, encoding="utf-8") as f:
                self._registry = ApiKeysRegistry(**json.load(f))
        except Exception as e:
            # Only the type: validation messages can quote plain-text keys.
            raise ApiKeysLoadError(
                f"Can't load API keys from {self._config_path} ({type(e).__name__})."
            ) from None
        logger.info(
            "Loaded %d API keys for OpenAI-compatible proxy", len(self._registry.keys)
        )

    def validate_token(self, token: str) -> ApiKeyConfig | None:
        """Validate a bearer token and return its config, or None if invalid.

        Keys are stored as hashes. Older files may still hold plain-text keys,
        which keep working until they are replaced.
        """
        # A stored hash is not a key. Without this check, the plain-text lookup
        # would accept a hash copied out of the file.
        if token.startswith(HASH_PREFIX):
            return None
        keys = self._registry.keys
        return keys.get(hash_key(token)) or keys.get(token)

    @property
    def key_count(self) -> int:
        """Number of registered API keys."""
        return len(self._registry.keys)
