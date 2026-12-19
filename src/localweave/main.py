"""LocalWeave Router — FastAPI application factory and lifespan."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from localweave.config import EnhancementRulesStore, Settings, get_settings
from localweave.container import AppContainer
from localweave.dashboard import create_dashboard_router
from localweave.enhancement import EnhancementService, LLMConfig
from localweave.memory import MemoryMCPClient, create_memory_router, get_session_storage
from localweave.middleware import (
    ActivityLoggingMiddleware,
    AuditContextMiddleware,
    BodySizeLimitMiddleware,
    OriginGuardMiddleware,
    RequestTimeoutMiddleware,
)
from localweave.middleware.persistent_activity import get_persistent_activity_log
from localweave.openai_compat import create_openai_compat_router
from localweave.openai_compat.auth import ApiKeyManager
from localweave.orchestrator import get_orchestrator_agent
from localweave.pipelines import DocumentationPipeline
from localweave.resilience import CircuitBreakerConfig, CircuitBreakerRegistry
from localweave.routes.audit import create_audit_router
from localweave.routes.clients import create_clients_router
from localweave.routes.enhancement import create_enhancement_router
from localweave.routes.health import create_health_router
from localweave.routes.mcp_proxy import create_mcp_proxy_router
from localweave.routes.pipelines import create_pipelines_router
from localweave.routes.servers import create_servers_router
from localweave.security.audit import (
    audit_admin_action,
    audit_event,
    setup_audit_logging,
)
from localweave.servers import ServerRegistry, Supervisor
from localweave.servers.mcp_gateway import _parse_server_filter, build_mcp_gateway
from localweave.tool_registry import create_tool_registry_router, get_tool_registry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

# Enhancement cache entry TTL (seconds); not user-configurable.
ENHANCEMENT_CACHE_TTL = 7200.0

# POST routes whose bodies are bounded by MAX_ENHANCEMENT_BODY_SIZE. These
# take a single prompt; /v1/* is excluded so long agent conversations pass.
ENHANCEMENT_BODY_LIMIT_PREFIXES = ("/llm/",)


def configure_logging(settings: Settings) -> None:
    """Apply LOG_LEVEL to the root logger."""
    logging.getLogger().setLevel(settings.log_level.upper())


def build_llm_config(settings: Settings) -> LLMConfig:
    """Local OpenAI-compatible LLM endpoint shared by enhancement + orchestrator."""
    return LLMConfig(
        base_url=f"http://{settings.llm_host}:{settings.llm_port}/v1",
        timeout=float(settings.llm_timeout),
        extra_headers=(
            {"Authorization": f"Bearer {settings.llm_api_key}"}
            if settings.llm_api_key
            else {}
        ),
    )


def build_enhancement_service(
    settings: Settings, llm_config: LLMConfig | None = None
) -> EnhancementService:
    """EnhancementService configured from settings (incl. CACHE_MAX_SIZE)."""
    return EnhancementService(
        rules_path=settings.enhancement_rules_config,
        llm_config=llm_config or build_llm_config(settings),
        cache_max_size=settings.cache_max_size,
        cache_ttl=ENHANCEMENT_CACHE_TTL,
        cache_persistent=settings.cache_persistent,
        cache_db_path=settings.cache_db_path,
        openrouter_enabled=settings.openrouter_enabled,
        openrouter_api_key=settings.openrouter_api_key,
        openrouter_base_url=settings.openrouter_base_url,
        openrouter_timeout=float(settings.openrouter_timeout),
        openrouter_default_model=settings.openrouter_default_model,
        cloud_models_path=settings.cloud_models_config,
    )


def build_circuit_breaker_registry(settings: Settings) -> CircuitBreakerRegistry:
    """Per-server breaker registry configured from CB_* settings."""
    return CircuitBreakerRegistry(
        CircuitBreakerConfig(
            failure_threshold=settings.cb_failure_threshold,
            recovery_timeout=float(settings.cb_recovery_timeout),
        )
    )


def allowed_origins(settings: Settings) -> list[str]:
    """Browser origins allowed to call the router.

    Always the loopback dashboard origins on the configured port, plus any
    comma-separated extras from CORS_ORIGINS.
    """
    port = settings.port
    origins = [
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://[::1]:{port}",
    ]
    for extra in settings.cors_origins.split(","):
        extra = extra.strip().rstrip("/")
        if extra and extra not in origins:
            origins.append(extra)
    return origins


async def _mount_gateway(app: FastAPI, container: AppContainer) -> None:
    """Mount or remount the FastMCP Streamable HTTP gateway at /mcp-direct."""
    if container.gateway_exit is not None:
        try:
            await container.gateway_exit()
        except Exception as exc:
            logger.warning("Error closing previous gateway lifespan: %s", exc)
        container.gateway_exit = None

    app.router.routes = [
        r
        for r in app.router.routes
        if not (hasattr(r, "path") and r.path == "/mcp-direct")
    ]

    if not container.registry or not container.supervisor:
        logger.warning("Cannot mount gateway: services not initialized")
        return

    server_filter = _parse_server_filter(container.settings.gateway_servers)
    gateway = build_mcp_gateway(
        container.supervisor,
        container.registry,
        server_filter=server_filter,
    )
    mcp_http_app = gateway.http_app(path="/mcp")
    ctx = mcp_http_app.lifespan(mcp_http_app)
    await ctx.__aenter__()

    async def _exit() -> None:
        await ctx.__aexit__(None, None, None)

    container.gateway_exit = _exit
    app.mount("/mcp-direct", mcp_http_app)
    logger.info("Mounted MCP gateway at /mcp-direct/mcp")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a LocalWeave FastAPI application."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings)
    rules_store = EnhancementRulesStore(resolved_settings.enhancement_rules_config)
    api_key_manager = ApiKeyManager(config_path=resolved_settings.api_keys_config)
    api_key_manager.load()

    container = AppContainer(
        settings=resolved_settings,
        rules_store=rules_store,
        api_key_manager=api_key_manager,
    )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        cfg = container.settings
        if cfg.host not in ("127.0.0.1", "localhost", "::1"):
            logger.warning(
                "Bound to %s: the router is reachable from other machines on the "
                "network. Use HOST=127.0.0.1 unless remote access is intended.",
                cfg.host,
            )

        log_dir = Path(cfg.data_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        setup_audit_logging(log_dir=log_dir, console_output=True)

        container.persistent_activity_log = get_persistent_activity_log(
            db_path=Path(cfg.activity_db_path)
        )
        await container.persistent_activity_log.initialize()

        container.session_storage = get_session_storage(
            db_path=Path(cfg.memory_db_path)
        )
        await container.session_storage.initialize()

        container.memory_mcp_client = MemoryMCPClient(
            supervisor_getter=lambda: container.supervisor
        )

        container.tool_registry = get_tool_registry(
            db_path=Path(cfg.tool_registry_db_path)
        )
        await container.tool_registry.initialize()

        container.registry = ServerRegistry(cfg.mcp_servers_config)
        await container.registry.load_async()
        container.supervisor = Supervisor(container.registry)
        await container.supervisor.start()

        await _mount_gateway(app_instance, container)

        container.circuit_breakers = build_circuit_breaker_registry(cfg)

        llm_config = build_llm_config(cfg)
        container.enhancement_service = build_enhancement_service(cfg, llm_config)
        await container.enhancement_service.initialize()

        container.documentation_pipeline = DocumentationPipeline(
            enhancement_service=container.enhancement_service,
            supervisor=container.supervisor,
        )

        container.orchestrator_agent = get_orchestrator_agent(
            llm_config, model=cfg.llm_orchestrator_model
        )
        await container.orchestrator_agent.initialize()

        yield

        logger.info("Shutting down LocalWeave Router")
        if container.gateway_exit is not None:
            try:
                await container.gateway_exit()
            except Exception as exc:
                logger.warning("Error closing gateway lifespan: %s", exc)
        if container.enhancement_service is not None:
            await container.enhancement_service.close()
        if container.orchestrator_agent is not None:
            await container.orchestrator_agent.close()
        if container.supervisor is not None:
            await container.supervisor.stop()

    app_instance = FastAPI(
        title="LocalWeave Router",
        description="Centralized MCP router with server management, prompt enhancement, and caching",
        version="2.0.0",
        lifespan=lifespan,
    )
    app_instance.state.container = container

    origins = allowed_origins(resolved_settings)
    app_instance.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app_instance.add_middleware(ActivityLoggingMiddleware)
    app_instance.add_middleware(AuditContextMiddleware)
    app_instance.add_middleware(RequestTimeoutMiddleware, timeout=60.0)
    app_instance.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=resolved_settings.max_enhancement_body_size,
        path_prefixes=ENHANCEMENT_BODY_LIMIT_PREFIXES,
    )
    # Outermost: reject foreign browser origins before any route runs
    # (CORS alone would still let simple cross-site POSTs execute).
    app_instance.add_middleware(OriginGuardMiddleware, allowed_origins=origins)

    static_path = Path(__file__).parent / "dashboard" / "templates" / "css"
    if static_path.exists():
        app_instance.mount(
            "/static/css", StaticFiles(directory=str(static_path)), name="static"
        )

    @app_instance.get("/", include_in_schema=False)
    async def _root_redirect():
        return RedirectResponse(url="/dashboard")

    async def _get_health() -> dict[str, Any]:
        return (
            container.supervisor.get_status_summary() if container.supervisor else {}
        )

    async def _get_stats() -> dict[str, Any]:
        if container.enhancement_service:
            return await container.enhancement_service.get_stats()
        return {}

    async def _get_servers() -> dict[str, Any]:
        if not container.supervisor or not container.registry:
            return {"servers": {}}
        servers: dict[str, Any] = {}
        for name in container.registry._servers:
            info = container.registry.get_process_info(name)
            servers[name] = {
                "status": info.status.value if info else "unknown",
                "pid": info.pid if info else None,
                "restart_count": info.restart_count if info else 0,
            }
        return {"servers": servers}

    async def _clear_cache() -> None:
        if not container.enhancement_service:
            return
        audit_event(
            event_type="admin_action",
            action="clear",
            resource_type="cache",
            resource_name="enhancement_cache",
            status="initiated",
        )
        try:
            await container.enhancement_service.clear_cache()
            audit_event(
                event_type="admin_action",
                action="clear",
                resource_type="cache",
                resource_name="enhancement_cache",
                status="success",
            )
        except Exception as exc:
            audit_event(
                event_type="admin_action",
                action="clear",
                resource_type="cache",
                resource_name="enhancement_cache",
                status="failed",
                error=str(exc),
            )
            raise

    async def _server_action(action: str, name: str) -> None:
        if not container.supervisor:
            raise ValueError("Supervisor not initialized")
        op = getattr(container.supervisor, f"{action}_server")
        audit_admin_action(action=action, server_name=name, status="initiated")
        try:
            await op(name)
            audit_admin_action(action=action, server_name=name, status="success")
        except Exception as exc:
            audit_admin_action(
                action=action, server_name=name, status="failed", error=str(exc)
            )
            raise

    async def _restart_server(name: str) -> None:
        await _server_action("restart", name)

    async def _start_server(name: str) -> None:
        await _server_action("start", name)

    async def _stop_server(name: str) -> None:
        await _server_action("stop", name)

    def _get_circuit_breakers() -> dict[str, Any]:
        if container.circuit_breakers:
            return container.circuit_breakers.get_all_stats()
        return {}

    async def _get_llm_info() -> dict[str, Any]:
        models: list[Any] = []
        cfg = container.settings
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    f"http://{cfg.llm_host}:{cfg.llm_port}/v1/models"
                )
                if resp.status_code == 200:
                    models = resp.json().get("data", [])
        except Exception:
            pass
        api_keys = [
            {
                "client_name": k.client_name,
                "enhance": k.enhance,
                "description": k.description,
            }
            for k in container.api_key_manager._registry.keys.values()
        ]
        return {"models": models, "api_keys": api_keys}

    async def _reload_api_keys() -> int:
        container.api_key_manager.reload()
        return container.api_key_manager.key_count

    async def _get_memory_info() -> dict[str, Any]:
        if container.session_storage:
            stats = await container.session_storage.get_stats()
            recent_sessions, _ = await container.session_storage.list_sessions(limit=5)
            return {"stats": stats, "recent_sessions": recent_sessions}
        return {"stats": {}, "recent_sessions": []}

    async def _get_tool_registry_info() -> dict[str, Any]:
        if container.tool_registry:
            stats = await container.tool_registry.get_stats()
            snapshots = await container.tool_registry.get_all_cached()
            return {"stats": stats, "snapshots": snapshots}
        return {"stats": {}, "snapshots": []}

    async def _rebuild_gateway() -> None:
        await _mount_gateway(app_instance, container)
        logger.info("Rebuilt MCP gateway after topology change")

    app_instance.include_router(
        create_dashboard_router(
            get_health=_get_health,
            get_stats=_get_stats,
            get_servers=_get_servers,
            clear_cache=_clear_cache,
            restart_server=_restart_server,
            start_server=_start_server,
            stop_server=_stop_server,
            get_circuit_breakers=_get_circuit_breakers,
            get_llm_info=_get_llm_info,
            reload_api_keys=_reload_api_keys,
            get_memory_info=_get_memory_info,
            get_tool_registry_info=_get_tool_registry_info,
        )
    )

    app_instance.include_router(
        create_openai_compat_router(
            enhancement_service=lambda: container.enhancement_service,
            circuit_breakers=lambda: container.circuit_breakers,
            api_key_manager=container.api_key_manager,
            llm_base_url=(
                f"http://{resolved_settings.llm_host}:{resolved_settings.llm_port}/v1"
            ),
            llm_timeout=float(resolved_settings.llm_timeout),
            llm_api_key=resolved_settings.llm_api_key,
        )
    )

    app_instance.include_router(
        create_memory_router(
            get_storage=lambda: container.session_storage,
            get_mcp_client=lambda: container.memory_mcp_client,
            get_enhancement_service=lambda: container.enhancement_service,
        )
    )

    app_instance.include_router(
        create_health_router(
            get_supervisor=lambda: container.supervisor,
            get_registry=lambda: container.registry,
            get_enhancement_service=lambda: container.enhancement_service,
            get_circuit_breakers=lambda: container.circuit_breakers,
        )
    )

    app_instance.include_router(
        create_servers_router(
            get_registry=lambda: container.registry,
            get_supervisor=lambda: container.supervisor,
            get_circuit_breakers=lambda: container.circuit_breakers,
            rebuild_gateway=_rebuild_gateway,
        )
    )

    app_instance.include_router(
        create_clients_router(get_rules_store=lambda: container.rules_store)
    )

    app_instance.include_router(
        create_mcp_proxy_router(
            get_registry=lambda: container.registry,
            get_supervisor=lambda: container.supervisor,
            get_circuit_breakers=lambda: container.circuit_breakers,
            get_tool_registry=lambda: container.tool_registry,
        )
    )

    app_instance.include_router(
        create_enhancement_router(
            get_enhancement_service=lambda: container.enhancement_service,
            get_orchestrator_agent=lambda: container.orchestrator_agent,
        )
    )

    app_instance.include_router(
        create_audit_router(
            get_activity_log=lambda: container.persistent_activity_log,
        )
    )

    app_instance.include_router(
        create_pipelines_router(
            get_documentation_pipeline=lambda: container.documentation_pipeline,
        )
    )

    app_instance.include_router(
        create_tool_registry_router(
            get_registry=lambda: container.tool_registry,
            get_supervisor=lambda: container.supervisor,
        )
    )

    @app_instance.get("/v1/health")
    async def health_v1() -> dict[str, Any]:
        payload: dict[str, Any] = {"status": "healthy"}
        if container.supervisor:
            summary = container.supervisor.get_status_summary()
            payload["servers"] = {
                "total": summary.get("total"),
                "running": summary.get("running"),
                "failed": summary.get("failed"),
            }
        return payload

    return app_instance


app = create_app()


def run() -> None:
    """Run LocalWeave Router via uvicorn."""
    import uvicorn

    cfg = get_settings()
    uvicorn.run(
        "localweave.main:app",
        host=cfg.host,
        port=cfg.port,
        log_level=cfg.log_level,
        reload=False,
    )


if __name__ == "__main__":
    run()
