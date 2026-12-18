"""
Keyring Manager for LocalWeave

Each credential is stored as a distinct Keychain item with
service=f"{service_name}:{key}" and account=$USER. The shell helper at
~/.shell_common.sh uses the same convention so a single lookup pattern
spans Python and shell.
"""

import getpass
import logging
from typing import Any

from localweave.security.audit import audit_credential_access

try:
    import keyring
    KEYRING_AVAILABLE = True
except ImportError:
    KEYRING_AVAILABLE = False

logger = logging.getLogger(__name__)


class KeyringManager:
    """Manages secure credential retrieval from system keyring."""

    def __init__(self, service_name: str = "localweave"):
        self.service_name = service_name
        # getpass.getuser() falls back to a pwd lookup when USER/LOGNAME are
        # unset (e.g., LaunchAgent context), unlike os.getenv("USER").
        self.username = getpass.getuser()
        self.enabled = KEYRING_AVAILABLE

        if not self.enabled:
            logger.warning(
                "keyring package not installed. "
                "Install with: pip install keyring"
            )

    def get_credential(self, key: str) -> str | None:
        """
        Retrieve a credential from the keyring.

        Args:
            key: The key name (e.g., "obsidian_api_key")

        Returns:
            The credential value or None if not found
        """
        if not self.enabled:
            logger.error(f"Cannot retrieve {key}: keyring not available")
            audit_credential_access(
                action="get",
                credential_key=key,
                status="failed",
                error="keyring not available"
            )
            return None

        try:
            value = keyring.get_password(f"{self.service_name}:{key}", self.username)
            if value:
                logger.debug(f"Retrieved credential: {key}")
                audit_credential_access(
                    action="get",
                    credential_key=key,
                    status="success"
                )
            else:
                logger.warning(f"Credential not found: {key}")
                audit_credential_access(
                    action="get",
                    credential_key=key,
                    status="failed",
                    error="credential not found"
                )
            return value
        except Exception as e:
            logger.error(f"Error retrieving credential {key}: {e}")
            audit_credential_access(
                action="get",
                credential_key=key,
                status="failed",
                error=str(e)
            )
            return None

    def set_credential(self, key: str, value: str) -> bool:
        """
        Store a credential in the keyring.

        Args:
            key: The key name
            value: The credential value

        Returns:
            True if successful, False otherwise
        """
        if not self.enabled:
            logger.error(f"Cannot store {key}: keyring not available")
            audit_credential_access(
                action="set",
                credential_key=key,
                status="failed",
                error="keyring not available"
            )
            return False

        try:
            keyring.set_password(f"{self.service_name}:{key}", self.username, value)
            logger.info(f"Stored credential: {key}")
            audit_credential_access(
                action="set",
                credential_key=key,
                status="success"
            )
            return True
        except Exception as e:
            logger.error(f"Error storing credential {key}: {e}")
            audit_credential_access(
                action="set",
                credential_key=key,
                status="failed",
                error=str(e)
            )
            return False

    def delete_credential(self, key: str) -> bool:
        """
        Delete a credential from the keyring.

        Args:
            key: The key name

        Returns:
            True if successful, False otherwise
        """
        if not self.enabled:
            logger.error(f"Cannot delete {key}: keyring not available")
            audit_credential_access(
                action="delete",
                credential_key=key,
                status="failed",
                error="keyring not available"
            )
            return False

        try:
            keyring.delete_password(f"{self.service_name}:{key}", self.username)
            logger.info(f"Deleted credential: {key}")
            audit_credential_access(
                action="delete",
                credential_key=key,
                status="success"
            )
            return True
        except keyring.errors.PasswordDeleteError:
            logger.warning(f"Credential not found, nothing to delete: {key}")
            audit_credential_access(
                action="delete",
                credential_key=key,
                status="not_found",
                error="credential not found in keyring"
            )
            return True
        except Exception as e:
            logger.error(f"Error deleting credential {key}: {e}")
            audit_credential_access(
                action="delete",
                credential_key=key,
                status="failed",
                error=str(e)
            )
            return False

    def process_env_config(self, env_config: dict[str, Any]) -> dict[str, str]:
        """
        Process environment configuration, retrieving values from keyring as needed.

        Supports two formats:
        1. Simple string: {"KEY": "value"}
        2. Keyring reference: {"KEY": {"source": "keyring", "key": "api_key"}}
           (resolves to service=f"{service_name}:{key}", account=$USER)

        Args:
            env_config: Environment configuration dictionary

        Returns:
            Processed environment variables with credentials resolved
        """
        processed = {}

        for env_key, env_value in env_config.items():
            # Skip comments
            if env_key.startswith("_"):
                continue

            # Handle keyring reference
            if isinstance(env_value, dict) and env_value.get("source") == "keyring":
                key = env_value.get("key")

                if not key:
                    logger.error(f"Missing 'key' in keyring config for {env_key}")
                    continue

                # Retrieve from keyring
                value = self.get_credential(key)
                if value is None:
                    logger.error(
                        f"Failed to retrieve {env_key} from keyring. "
                        f"Set with: keyring.set_password("
                        f"'{self.service_name}:{key}', '{self.username}', 'YOUR_VALUE')"
                    )
                    # Don't add to env if missing - let MCP server fail with clear error
                    continue

                # Validate credential is not empty or whitespace-only
                if not value or not value.strip():
                    logger.error(
                        f"{env_key}: Retrieved empty or whitespace-only credential from keyring. "
                        f"Please set a valid value."
                    )
                    continue

                processed[env_key] = value

            # Handle static string value
            elif isinstance(env_value, str):
                processed[env_key] = env_value

            else:
                logger.warning(f"Unknown env value type for {env_key}: {type(env_value)}")

        return processed


# Global instance
_keyring_manager: KeyringManager | None = None


def get_keyring_manager(service_name: str = "localweave") -> KeyringManager:
    """Get or create the global KeyringManager instance."""
    global _keyring_manager
    if _keyring_manager is None:
        _keyring_manager = KeyringManager(service_name)
    return _keyring_manager
