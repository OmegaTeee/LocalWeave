"""Application dependency container attached to ``app.state.container``."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

from localweave.config.rules_store import EnhancementRulesStore
from localweave.config.settings import Settings
from localweave.enhancement import EnhancementService
from localweave.memory import MemoryMCPClient
from localweave.openai_compat.auth import ApiKeyManager
from localweave.orchestrator import OrchestratorAgent
from localweave.pipelines import DocumentationPipeline
from localweave.resilience import CircuitBreakerRegistry
from localweave.servers import ServerRegistry, Supervisor


@dataclass
class AppContainer:
    """Holds all runtime services initialized during FastAPI lifespan."""

    settings: Settings
    rules_store: EnhancementRulesStore
    api_key_manager: ApiKeyManager
    registry: ServerRegistry | None = None
    supervisor: Supervisor | None = None
    enhancement_service: EnhancementService | None = None
    circuit_breakers: CircuitBreakerRegistry | None = None
    documentation_pipeline: DocumentationPipeline | None = None
    orchestrator_agent: OrchestratorAgent | None = None
    persistent_activity_log: Any = None
    session_storage: Any = None
    memory_mcp_client: MemoryMCPClient | None = None
    tool_registry: Any = None
    gateway_exit: Callable[[], Coroutine[Any, Any, None]] | None = field(
        default=None, repr=False
    )
