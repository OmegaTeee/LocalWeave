"""Application settings using Pydantic Settings."""

import getpass
import logging
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings

logger = logging.getLogger(__name__)

_KEYRING_SERVICE = "localweave"


class Settings(BaseSettings):
    """Application settings with environment variable and .env support."""

    model_config = {
        "env_file": ".env",
        "env_prefix": "",
        "case_sensitive": False,
        "extra": "ignore",
    }

    # Server
    host: str = "127.0.0.1"
    port: int = 9100
    # Extra browser origins allowed to call the router (comma-separated).
    # Loopback origins on `port` are always allowed.
    cors_origins: str = ""

    # Local LLM server (LM Studio, Ollama, llama-server, or any OpenAI-compatible server)
    llm_host: str = "127.0.0.1"
    llm_port: int = 9180
    llm_model: str = "lfm2"
    llm_timeout: int = 120
    llm_orchestrator_model: str = "lfm2"
    llm_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("LLM_API_KEY", "LM_API_TOKEN"),
    )

    # Directories
    config_dir: str = "configs"
    data_dir: str = ""
    workspace_root: str = ""

    # Cache
    cache_max_size: int = 1000
    cache_persistent: bool = True
    cache_db_path: str = ""
    activity_db_path: str = ""
    memory_db_path: str = ""
    tool_registry_db_path: str = ""
    audit_log_path: str = ""
    audit_checksum_path: str = ""

    # OpenRouter (cloud fallback)
    openrouter_enabled: bool = False
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_api_key: str = ""
    openrouter_timeout: int = 30
    openrouter_default_model: str = "deepseek/deepseek-r1-0528:free"

    # Circuit Breaker
    cb_failure_threshold: int = 3
    cb_recovery_timeout: int = 30

    # Max request body (bytes) for POST /llm/* enhancement routes; larger -> 413
    max_enhancement_body_size: int = 1_048_576

    # Config file paths (resolved relative to config_dir when relative)
    mcp_servers_config: str = "mcp-servers.json"
    enhancement_rules_config: str = "enhancement-rules.json"
    api_keys_config: str = "api-keys.json"
    cloud_models_config: str = "cloud-models.json"

    # MCP Gateway filter (comma-separated server names; empty = all)
    gateway_servers: str = ""

    # Logging (applied to the root logger and uvicorn)
    log_level: Literal["critical", "error", "warning", "info", "debug"] = "info"

    @field_validator("log_level", mode="before")
    @classmethod
    def _lowercase_log_level(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    def _resolve_config_path(self, raw_path: str) -> str:
        path = Path(raw_path)
        if path.is_absolute():
            return str(path)
        base = Path(self.config_dir)
        # Support legacy "configs/foo.json" values without doubling the directory
        if path.parts and path.parts[0] == base.name:
            return str(path)
        return str(base / path)

    def model_post_init(self, __context: object) -> None:
        if not self.workspace_root:
            self.workspace_root = str(Path.cwd())
        if not self.data_dir:
            self.data_dir = str(Path.home() / ".localweave")

        data = Path(self.data_dir)
        if not self.cache_db_path:
            self.cache_db_path = str(data / "cache.db")
        if not self.activity_db_path:
            self.activity_db_path = str(data / "activity.db")
        if not self.memory_db_path:
            self.memory_db_path = str(data / "memory.db")
        if not self.tool_registry_db_path:
            self.tool_registry_db_path = str(data / "tool_registry.db")
        if not self.audit_log_path:
            self.audit_log_path = str(data / "audit.log")
        if not self.audit_checksum_path:
            self.audit_checksum_path = str(data / "audit_checksums.json")

        self.mcp_servers_config = self._resolve_config_path(self.mcp_servers_config)
        self.enhancement_rules_config = self._resolve_config_path(
            self.enhancement_rules_config
        )
        self.api_keys_config = self._resolve_config_path(self.api_keys_config)
        self.cloud_models_config = self._resolve_config_path(self.cloud_models_config)

        if not self.openrouter_api_key:
            self.openrouter_api_key = _get_from_keyring("openrouter_api_key")
        if not self.llm_api_key:
            self.llm_api_key = _get_from_keyring("lm_api_token") or None

        host = self.llm_host
        if "://" in host:
            host = host.split("://", 1)[1]
        if ":" in host:
            host = host.split(":", 1)[0]
        self.llm_host = host


def _get_from_keyring(key: str) -> str:
    """Retrieve a secret from the OS keyring if available."""
    try:
        import keyring as kr

        username = getpass.getuser()
        value = kr.get_password(f"{_KEYRING_SERVICE}:{key}", username)
        if value:
            logger.debug("Resolved %s from keyring", key)
            return value
    except Exception as exc:
        logger.debug("Keyring lookup failed for %s: %s", key, exc)
    return ""


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
