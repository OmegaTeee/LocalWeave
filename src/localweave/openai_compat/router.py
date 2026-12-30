"""OpenAI-compatible API router.

Provides /v1/chat/completions and /v1/models endpoints that desktop apps
(Cursor, Raycast, Obsidian) can use as a drop-in OpenAI replacement.
Requests are authenticated via bearer tokens, optionally enhanced,
and forwarded to the LLM server with circuit breaker protection.
"""

import json
import logging
import uuid
from collections.abc import Callable, Coroutine
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from localweave.enhancement.llm_client import (
    LLMClient,
    LLMConfig,
    LLMConnectionError,
    LLMError,
    LLMUpstreamError,
    upstream_error_message,
)
from localweave.openai_compat.auth import ApiKeyManager, ApiKeysLoadError
from localweave.openai_compat.models import (
    ApiKeyConfig,
    ChatCompletionRequest,
    ResponsesRequest,
)
from localweave.security.audit import audit_event

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)


def _validation_error_body(e: RequestValidationError) -> dict[str, Any]:
    """Convert a request validation error into OpenAI's error envelope.

    ``param`` names the first offending body field (dotted for nested
    fields); ``message`` lists every problem so none is hidden.
    """
    problems = []
    first_param = None
    for err in e.errors():
        loc = [str(p) for p in err.get("loc", ())]
        if loc and loc[0] == "body":
            loc = loc[1:]
        param = ".".join(loc) or None
        first_param = first_param or param
        problems.append(f"{param}: {err.get('msg')}" if param else err.get("msg"))
    return {
        "error": {
            "message": "; ".join(str(p) for p in problems) or "Invalid request",
            "type": "invalid_request_error",
            "param": first_param,
            "code": None,
        }
    }


class OpenAIErrorRoute(APIRoute):
    """Route class that returns errors in OpenAI's top-level envelope.

    FastAPI serialises ``HTTPException(detail=...)`` as ``{"detail": ...}`` and
    validation errors as ``{"detail": [...]}``. OpenAI SDKs read ``error`` at
    the top level, so on /v1 routes both become ``{"error": {...}}``. An
    HTTPException whose detail is not already an ``{"error": ...}`` dict is
    re-raised unchanged. Errors raised after a stream starts are sent as SSE
    events by the streaming generators and never reach this handler.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def openai_error_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except HTTPException as e:
                if isinstance(e.detail, dict) and "error" in e.detail:
                    return JSONResponse(
                        e.detail, status_code=e.status_code, headers=e.headers
                    )
                raise
            except RequestValidationError as e:
                return JSONResponse(_validation_error_body(e), status_code=422)

        return openai_error_handler


def create_openai_compat_router(
    enhancement_service: Callable[[], Any],
    circuit_breakers: Callable[[], Any],
    api_key_manager: ApiKeyManager,
    llm_base_url: str = "http://localhost:1234/v1",
    llm_timeout: float = 120.0,
    llm_api_key: str | None = None,
) -> APIRouter:
    """Create the OpenAI-compatible API router with injected dependencies.

    Dependencies that are initialized lazily (during lifespan) are passed
    as getter callables, matching the dashboard router pattern.

    Args:
        enhancement_service: Callable returning EnhancementService (may return None before startup)
        circuit_breakers: Callable returning CircuitBreakerRegistry (may return None before startup)
        api_key_manager: Manages bearer token validation (loaded at module level)
        llm_base_url: LLM server's OpenAI-compat base URL
        llm_timeout: Timeout for LLM requests in seconds
        llm_api_key: Optional API key for authenticating with the LLM server

    Returns:
        Configured APIRouter for /v1/ endpoints
    """
    router = APIRouter(
        prefix="/v1", tags=["openai-compat"], route_class=OpenAIErrorRoute
    )

    # Shared LLM client for non-streaming requests
    _llm_client = LLMClient(
        LLMConfig(
            base_url=llm_base_url,
            timeout=llm_timeout,
            extra_headers=(
                {"Authorization": f"Bearer {llm_api_key}"}
                if llm_api_key
                else {}
            ),
        )
    )

    # --- Auth dependency (closure over api_key_manager) ---

    async def authenticate(
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    ) -> ApiKeyConfig:
        """Validate bearer token and return the associated API key config."""
        if not credentials:
            raise HTTPException(
                status_code=401,
                detail={
                    "error": {
                        "message": "Missing bearer token",
                        "type": "invalid_request_error",
                    }
                },
                headers={"WWW-Authenticate": "Bearer"},
            )

        config = api_key_manager.validate_token(credentials.credentials)
        if not config:
            audit_event(
                event_type="auth_failure",
                action="validate",
                resource_type="api_key",
                resource_name="openai_compat",
                status="failed",
                error="Invalid bearer token",
            )
            raise HTTPException(
                status_code=401,
                detail={
                    "error": {
                        "message": "Invalid API key",
                        "type": "invalid_request_error",
                    }
                },
                headers={"WWW-Authenticate": "Bearer"},
            )

        return config

    # --- Shared enhancement helper ---

    async def _maybe_enhance(
        messages: list[dict[str, str]],
        request: Request,
        api_key_cfg: ApiKeyConfig,
    ) -> list[dict[str, str]]:
        """Optionally enhance the last user message in-place.

        Returns the (possibly modified) messages list. Enhancement failure
        is non-fatal — returns original messages on any error.
        """
        svc = enhancement_service() if api_key_cfg.enhance else None
        if not svc:
            return messages

        privacy_override = None
        raw_privacy = request.headers.get("X-Privacy-Level")
        if raw_privacy:
            try:
                from localweave.enhancement import PrivacyLevel

                privacy_override = PrivacyLevel(raw_privacy)
            except ValueError:
                logger.warning("Invalid X-Privacy-Level: %s", raw_privacy)

        last_user_idx = _find_last_user_message(messages)
        if last_user_idx is not None:
            original = messages[last_user_idx]["content"]
            try:
                result = await svc.enhance(
                    prompt=original,
                    client_name=api_key_cfg.client_name,
                    privacy_override=privacy_override,
                )
                if result.was_enhanced:
                    messages[last_user_idx] = {
                        **messages[last_user_idx],
                        "content": result.enhanced,
                    }
                    logger.info(
                        "Enhanced last user message for client=%s cached=%s",
                        api_key_cfg.client_name,
                        result.cached,
                    )
            except Exception as e:
                logger.warning(
                    "Enhancement failed for %s: %s", api_key_cfg.client_name, e
                )

        return messages

    # --- Endpoints ---

    @router.post("/chat/completions")
    async def chat_completions(
        body: ChatCompletionRequest,
        request: Request,
        api_key: ApiKeyConfig = Depends(authenticate),
    ):
        """OpenAI-compatible chat completion endpoint.

        Supports both streaming (SSE) and non-streaming modes.
        Optionally enhances the last user message before forwarding to LLM server.
        """
        client_name = api_key.client_name

        audit_event(
            event_type="openai_proxy",
            action="chat_completion",
            resource_type="llm",
            resource_name=body.model,
            status="initiated",
            client_name=client_name,
            stream=body.stream,
        )

        # Guard: reject OpenAPI swagger placeholder model names. Spaces are NOT
        # rejected — clients like Qwen Code's VS Code Companion send the provider
        # display name (e.g. "LocalWeave Router · Qwen3 4B Instruct") as the model
        # field; rejecting those produced 422s for valid provider configurations.
        if not body.model or body.model.strip() in ("", "string", "model"):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": {
                        "message": (
                            f"Invalid model name: '{body.model}'. "
                            "Provide a valid model name (e.g. 'qwen3-4b-instruct-2507')."
                        ),
                        "type": "invalid_request_error",
                        "param": "model",
                        "code": "invalid_model_name",
                    }
                },
            )

        # Circuit breaker check (isolated per model so one bad model name
        # can't trip the breaker for every other model/client).
        cb_registry = circuit_breakers()
        breaker = cb_registry.get(f"llm-proxy:{body.model}") if cb_registry else None
        if breaker:
            try:
                breaker.check()
            except Exception as exc:
                audit_event(
                    event_type="openai_proxy",
                    action="chat_completion",
                    resource_type="llm",
                    resource_name=body.model,
                    status="failed",
                    error="Circuit breaker open",
                )
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error": {
                            "message": "Service temporarily unavailable — LLM circuit breaker open",
                            "type": "server_error",
                        }
                    },
                ) from exc

        # Enhancement: optionally enhance the last user message
        messages = [msg.copy() for msg in body.messages]
        messages = await _maybe_enhance(messages, request, api_key)

        # Build payload for LLM server
        payload: dict[str, Any] = {
            "model": body.model,
            "messages": messages,
            "temperature": body.temperature,
            "stream": body.stream,
        }
        extra_params = body.passthrough_params()
        payload.update(extra_params)
        if body.max_tokens is not None:
            payload["max_tokens"] = body.max_tokens
        if body.tools is not None:
            payload["tools"] = body.tools
        if body.tool_choice is not None:
            payload["tool_choice"] = body.tool_choice

        # --- Streaming response ---
        if body.stream:
            return StreamingResponse(
                _stream_with_breaker(payload, breaker, _llm_client, body.model),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

        # --- Non-streaming response ---
        try:
            response = await _llm_client.chat_completion(
                model=body.model,
                messages=messages,
                temperature=body.temperature,
                max_tokens=body.max_tokens,
                tools=body.tools,
                tool_choice=body.tool_choice,
                extra_params=extra_params,
            )
            if breaker:
                breaker.record_success()
            audit_event(
                event_type="openai_proxy",
                action="chat_completion",
                resource_type="llm",
                resource_name=body.model,
                status="success",
                stream=False,
            )
            return response.model_dump()

        except (LLMConnectionError, LLMError, httpx.HTTPError) as e:
            _handle_llm_error(e, breaker, "chat_completion", body.model)

    @router.get("/models")
    async def list_models():
        """List available models in OpenAI format.

        Unauthenticated — model listing is non-sensitive and clients
        like Raycast call this without a bearer token during provider
        discovery.
        """
        try:
            models = await _llm_client.list_models()
            return {"object": "list", "data": models, "models": models}
        except Exception as e:
            raise HTTPException(
                status_code=502,
                detail={
                    "error": {
                        "message": f"Cannot reach LLM server: {e}",
                        "type": "server_error",
                    }
                },
            ) from e

    @router.get("/api/version")
    async def api_version():
        """Version endpoint for client discovery.

        Raycast probes this to verify the provider is alive.
        Returns a minimal version response to prevent 404 errors.
        """
        return {"version": "0.1.0"}

    @router.post("/api-keys/reload")
    async def reload_api_keys():
        """Reload API keys from config file (admin endpoint, no auth)."""
        try:
            api_key_manager.reload()
        except ApiKeysLoadError as e:
            audit_event(
                event_type="admin_action",
                action="reload",
                resource_type="config",
                resource_name="api_keys",
                status="failed",
                error=str(e),
            )
            raise HTTPException(
                status_code=500,
                detail={"error": {"message": str(e), "type": "server_error"}},
            ) from e
        audit_event(
            event_type="admin_action",
            action="reload",
            resource_type="config",
            resource_name="api_keys",
            status="success",
        )
        return {
            "message": "API keys reloaded",
            "count": api_key_manager.key_count,
            "config_path": str(api_key_manager.config_path),
        }

    @router.post("/responses")
    async def responses(
        body: ResponsesRequest,
        request: Request,
        api_key: ApiKeyConfig = Depends(authenticate),
    ):
        """OpenAI Responses API endpoint (non-streaming).

        Translates Responses API format to Chat Completions, proxies to
        LLM server, and wraps the result back into Responses API shape.
        """
        client_name = api_key.client_name

        audit_event(
            event_type="openai_proxy",
            action="responses",
            resource_type="llm",
            resource_name=body.model,
            status="initiated",
            client_name=client_name,
        )

        # Guard: reject OpenAPI swagger placeholder model names. Spaces are NOT
        # rejected — see notes on the matching guard in chat_completions.
        if not body.model or body.model.strip() in ("", "string", "model"):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": {
                        "message": (
                            f"Invalid model name: '{body.model}'. "
                            "Provide a valid model name (e.g. 'qwen3-4b-instruct-2507')."
                        ),
                        "type": "invalid_request_error",
                        "param": "model",
                        "code": "invalid_model_name",
                    }
                },
            )

        # Circuit breaker check (isolated per model so one bad model name
        # can't trip the breaker for every other model/client).
        cb_registry = circuit_breakers()
        breaker = cb_registry.get(f"llm-proxy:{body.model}") if cb_registry else None
        if breaker:
            try:
                breaker.check()
            except Exception as exc:
                audit_event(
                    event_type="openai_proxy",
                    action="responses",
                    resource_type="llm",
                    resource_name=body.model,
                    status="failed",
                    error="Circuit breaker open",
                )
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error": {
                            "message": "Service temporarily unavailable — LLM circuit breaker open",
                            "type": "server_error",
                        }
                    },
                ) from exc

        # Translate Responses API input → Chat Completions messages
        messages = _translate_responses_to_messages(body.input, body.instructions)
        messages = await _maybe_enhance(messages, request, api_key)

        model = body.model
        temperature = (
            body.temperature if body.temperature is not None else 0.7
        )
        max_tokens = body.max_output_tokens
        chat_tools = _responses_tools_to_chat(body.tools)
        chat_tool_choice = _responses_tool_choice_to_chat(body.tool_choice)

        # --- Streaming response ---
        # Emit `response.created` IMMEDIATELY (before awaiting the model) so the
        # client sees the stream is live and won't time out / reconnect on slow
        # backends. The model is awaited inside the generator, after the first
        # byte has gone out.
        if body.stream:
            resp_id = f"resp_{uuid.uuid4().hex[:24]}"

            async def _stream_responses_live():
                # 1. First byte: response.created (model not yet awaited).
                yield _response_created_event(resp_id, model)

                # 2. Await the completion. Errors here can't raise out of the
                #    generator (the response has already started) — emit a
                #    terminal SSE error event instead.
                try:
                    completion = await _llm_client.chat_completion(
                        model=model,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        tools=chat_tools,
                        tool_choice=chat_tool_choice,
                    )
                    if breaker:
                        breaker.record_success()
                    audit_event(
                        event_type="openai_proxy",
                        action="responses",
                        resource_type="llm",
                        resource_name=model,
                        status="success",
                        stream=True,
                    )
                except (LLMConnectionError, LLMError, httpx.HTTPError) as e:
                    if breaker:
                        breaker.record_failure(e)
                    logger.error(
                        "Streaming /responses error for model=%s: %s", model, e
                    )
                    audit_event(
                        event_type="openai_proxy",
                        action="responses",
                        resource_type="llm",
                        resource_name=model,
                        status="failed",
                        error=str(e),
                    )
                    yield _sse_event("error", {"error": {"message": str(e)}})
                    yield "data: [DONE]\n\n"
                    return

                # 3. Remaining events (created already emitted above).
                resp_dict = completion.model_dump()
                async for chunk in _stream_responses(
                    resp_dict, model, emit_created=False, resp_id=resp_id
                ):
                    yield chunk

            return StreamingResponse(
                _stream_responses_live(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )

        # --- Non-streaming response ---
        try:
            response = await _llm_client.chat_completion(
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                tools=chat_tools,
                tool_choice=chat_tool_choice,
            )
            if breaker:
                breaker.record_success()

            audit_event(
                event_type="openai_proxy",
                action="responses",
                resource_type="llm",
                resource_name=model,
                status="success",
                stream=False,
            )

            return _build_responses_response(response.model_dump())

        except (LLMConnectionError, LLMError, httpx.HTTPError) as e:
            _handle_llm_error(e, breaker, "responses", body.model)

    return router


# --- Helper functions ---


def _sse_event(event_type: str, data: dict) -> str:
    """Format a single SSE event with an `event:`/`data:` pair."""
    return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"


def _response_created_event(resp_id: str, model: str) -> str:
    """Build the `response.created` SSE event (status in_progress, empty output).

    Emitted immediately when a stream opens — before the model is awaited — so
    streaming clients see the connection is live and don't time out / reconnect.
    """
    return _sse_event(
        "response.created",
        {
            "type": "response.created",
            "response": {
                "id": resp_id,
                "object": "response",
                "status": "in_progress",
                "model": model,
                "output": [],
            },
        },
    )


async def _stream_responses(
    resp: dict,
    model: str,
    *,
    emit_created: bool = True,
    resp_id: str | None = None,
):
    """Yield an OpenAI Responses API SSE event sequence from a completed chat.

    `resp` is the dict from LLMClient.chat_completion(...).model_dump(). Emits a
    buffered (non-incremental) event stream: text content is delivered as a
    single delta, and any tool_calls become function_call items.

    When `emit_created` is False the leading `response.created` event is skipped
    (the live streaming path emits it up front, before awaiting the model, and
    passes its pre-generated `resp_id` so the id stays consistent across
    `response.created` and `response.completed`).
    """
    choices = resp.get("choices") or []
    message = choices[0].get("message", {}) if choices else {}
    text = message.get("content") or ""
    tool_calls = message.get("tool_calls") or []

    if resp_id is None:
        resp_id = f"resp_{uuid.uuid4().hex[:24]}"

    # response.created
    if emit_created:
        yield _response_created_event(resp_id, model)

    output_index = 0

    # --- Text message item ---
    if text:
        item_id = "msg_0"
        yield _sse_event(
            "response.output_item.added",
            {
                "type": "response.output_item.added",
                "output_index": output_index,
                "item": {
                    "type": "message",
                    "id": item_id,
                    "status": "in_progress",
                    "role": "assistant",
                    "content": [],
                },
            },
        )
        yield _sse_event(
            "response.content_part.added",
            {
                "type": "response.content_part.added",
                "item_id": item_id,
                "output_index": output_index,
                "content_index": 0,
                "part": {"type": "output_text", "text": "", "annotations": []},
            },
        )
        yield _sse_event(
            "response.output_text.delta",
            {
                "type": "response.output_text.delta",
                "item_id": item_id,
                "output_index": output_index,
                "content_index": 0,
                "delta": text,
            },
        )
        yield _sse_event(
            "response.output_text.done",
            {
                "type": "response.output_text.done",
                "item_id": item_id,
                "output_index": output_index,
                "content_index": 0,
                "text": text,
            },
        )
        yield _sse_event(
            "response.content_part.done",
            {
                "type": "response.content_part.done",
                "item_id": item_id,
                "output_index": output_index,
                "content_index": 0,
                "part": {"type": "output_text", "text": text, "annotations": []},
            },
        )
        yield _sse_event(
            "response.output_item.done",
            {
                "type": "response.output_item.done",
                "output_index": output_index,
                "item": {
                    "type": "message",
                    "id": item_id,
                    "status": "completed",
                    "role": "assistant",
                    "content": [
                        {"type": "output_text", "text": text, "annotations": []}
                    ],
                },
            },
        )
        output_index += 1

    # --- Function call items ---
    for i, call in enumerate(tool_calls):
        fn = call.get("function", {}) if isinstance(call, dict) else {}
        call_id = call.get("id", f"call_{i}")
        name = fn.get("name", "")
        arguments = fn.get("arguments", "") or ""
        item_id = f"fc_{i}"

        item = {
            "type": "function_call",
            "id": item_id,
            "call_id": call_id,
            "name": name,
            "arguments": arguments,
        }
        yield _sse_event(
            "response.output_item.added",
            {
                "type": "response.output_item.added",
                "output_index": output_index,
                "item": {**item, "status": "in_progress"},
            },
        )
        yield _sse_event(
            "response.function_call_arguments.delta",
            {
                "type": "response.function_call_arguments.delta",
                "item_id": item_id,
                "output_index": output_index,
                "call_id": call_id,
                "delta": arguments,
            },
        )
        yield _sse_event(
            "response.function_call_arguments.done",
            {
                "type": "response.function_call_arguments.done",
                "item_id": item_id,
                "output_index": output_index,
                "call_id": call_id,
                "arguments": arguments,
            },
        )
        yield _sse_event(
            "response.output_item.done",
            {
                "type": "response.output_item.done",
                "output_index": output_index,
                "item": {**item, "status": "completed"},
            },
        )
        output_index += 1

    # response.completed — reuse the same resp_id as response.created so the
    # client sees one consistent response id across the stream.
    completed = _build_responses_response(resp)
    completed["id"] = resp_id
    yield _sse_event(
        "response.completed",
        {
            "type": "response.completed",
            "response": completed,
        },
    )
    yield "data: [DONE]\n\n"


def _upstream_error_body(e: LLMUpstreamError) -> dict[str, Any]:
    """OpenAI-style error body carrying the LLM server's own status and message."""
    return {
        "error": {
            "message": e.message,
            "type": "invalid_request_error" if e.status_code < 500 else "server_error",
            "code": e.status_code,
        }
    }


def _handle_llm_error(
    e: Exception,
    breaker: Any,
    action: str,
    model: str,
) -> None:
    """Record failure and raise HTTPException for LLM errors.

    Shared by /chat/completions and /responses endpoints.
    Always raises — does not return.

    An upstream 4xx is the request's fault, not the server's: it keeps its
    status and message and does not count against the circuit breaker.
    """
    client_error = isinstance(e, LLMUpstreamError) and e.status_code < 500
    if breaker:
        if client_error:
            breaker.record_success()  # the server answered
        else:
            breaker.record_failure(e)
    audit_event(
        event_type="openai_proxy",
        action=action,
        resource_type="llm",
        resource_name=model,
        status="failed",
        error=str(e),
    )
    if isinstance(e, LLMUpstreamError):
        raise HTTPException(
            status_code=e.status_code if client_error else 502,
            detail=_upstream_error_body(e),
        )
    if isinstance(e, LLMConnectionError):
        raise HTTPException(
            status_code=502,
            detail={
                "error": {
                    "message": f"Cannot reach LLM server: {e}",
                    "type": "server_error",
                }
            },
        )
    raise HTTPException(
        status_code=502,
        detail={"error": {"message": str(e), "type": "server_error"}},
    )


def _find_last_user_message(messages: list[dict[str, str]]) -> int | None:
    """Find the index of the last user message in the conversation."""
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            return i
    return None


def _flatten_content(content: str | list[dict]) -> str:
    """Flatten Responses API content to a plain string.

    Content can be a string or an array of content blocks like:
    [{"type": "input_text", "text": "hello"}]

    Extracts and joins the text from all blocks.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(block.get("text", ""))
        return "".join(parts)
    return str(content)


def _responses_tools_to_chat(
    tools: list[dict] | None,
) -> list[dict] | None:
    """Translate Responses-format tools to Chat Completions shape.

    Responses (codex) sends flat tools:
        {"type": "function", "name": "X", "description": "...",
         "parameters": {...}, "strict": false}
    Chat Completions (LM Studio) wants them nested under "function":
        {"type": "function", "function": {"name": "X", ...}}

    Flat function tools are wrapped; tools that already carry a nested
    "function" key pass through unchanged. Returns None if input is None.
    """
    if tools is None:
        return None

    translated: list[dict] = []
    for tool in tools:
        if (
            isinstance(tool, dict)
            and tool.get("type") == "function"
            and "name" in tool
            and "function" not in tool
        ):
            # Preserve every field except the wrapper "type" — keeps name,
            # description, parameters, strict, and any future Responses-tool metadata.
            fn: dict[str, Any] = {k: v for k, v in tool.items() if k != "type"}
            translated.append({"type": "function", "function": fn})
        else:
            translated.append(tool)
    return translated


def _responses_tool_choice_to_chat(tc: Any) -> Any:
    """Translate a Responses-format tool_choice to Chat Completions shape.

    Strings ("auto"/"none"/"required") pass through. A flat dict with a
    top-level "name" ({"type": "function", "name": "X"}) is nested into
    {"type": "function", "function": {"name": "X"}}. Anything else (None,
    already-nested dicts) passes through unchanged.
    """
    if isinstance(tc, dict) and "name" in tc and "function" not in tc:
        return {"type": "function", "function": {"name": tc["name"]}}
    return tc


def _translate_responses_to_messages(
    input_data: str | list[dict],
    instructions: str | None,
) -> list[dict[str, Any]]:
    """Convert Responses API input + instructions to Chat Completions messages.

    Args:
        input_data: String (single user message) or array of input items.
            Message items carry a string or array of content blocks. codex's
            multi-turn loops also send `function_call` and
            `function_call_output` items, which become assistant tool_calls and
            tool-role messages respectively.
        instructions: Optional system prompt to prepend.

    Returns:
        List of message dicts for Chat Completions API. Tool messages hold
        non-str values (content None, tool_calls lists), hence dict[str, Any].
    """
    messages: list[dict[str, Any]] = []

    if instructions:
        messages.append({"role": "system", "content": instructions})

    if isinstance(input_data, str):
        messages.append({"role": "user", "content": input_data})
    else:
        for item in input_data:
            item_type = item.get("type")
            if item_type == "function_call":
                messages.append({
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": item.get("call_id", ""),
                            "type": "function",
                            "function": {
                                "name": item.get("name", ""),
                                "arguments": item.get("arguments", "") or "",
                            },
                        }
                    ],
                })
            elif item_type == "function_call_output":
                output = item.get("output", "")
                messages.append({
                    "role": "tool",
                    "tool_call_id": item.get("call_id", ""),
                    "content": output if isinstance(output, str) else str(output),
                })
            else:
                # message item (type absent or "message")
                messages.append({
                    "role": item.get("role", "user"),
                    "content": _flatten_content(item.get("content", "")),
                })

    return messages


def _build_responses_response(chat_response: dict) -> dict:
    """Wrap a Chat Completions response dict into Responses API format.

    Args:
        chat_response: Raw dict from LLMClient.chat_completion().model_dump()

    Returns:
        Dict matching the OpenAI Responses API shape.
    """
    choices = chat_response.get("choices") or []
    if not choices:
        return {
            "id": f"resp_{uuid.uuid4().hex[:24]}",
            "object": "response",
            "created_at": chat_response.get("created", 0),
            "model": chat_response.get("model", ""),
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": ""}],
                }
            ],
            "output_text": "",
            "usage": None,
        }

    message = choices[0].get("message", {})
    text = message.get("content") or ""
    tool_calls = message.get("tool_calls") or []
    # LM Studio uses "reasoning" (v0.3.23+), others use "reasoning_content"
    reasoning = message.get("reasoning") or message.get("reasoning_content")

    output: list[dict] = []

    # Emit a message item when there is text or reasoning to report. When the
    # model only returns tool_calls (content None), skip the empty message so
    # the output is purely function_call items.
    if text or reasoning or not tool_calls:
        content_blocks = []
        if reasoning:
            content_blocks.append({"type": "thinking", "thinking": reasoning})
        content_blocks.append({"type": "output_text", "text": text})
        output.append(
            {
                "type": "message",
                "role": "assistant",
                "content": content_blocks,
            }
        )

    # Append function_call items for any tool_calls.
    for i, call in enumerate(tool_calls):
        fn = call.get("function", {}) if isinstance(call, dict) else {}
        output.append(
            {
                "type": "function_call",
                "id": f"fc_{i}",
                "call_id": call.get("id", f"call_{i}"),
                "name": fn.get("name", ""),
                "arguments": fn.get("arguments", "") or "",
            }
        )

    # Map usage field names: prompt_tokens → input_tokens
    raw_usage = chat_response.get("usage")
    usage = None
    if raw_usage:
        usage = {
            "input_tokens": raw_usage.get("prompt_tokens", 0),
            "output_tokens": raw_usage.get("completion_tokens", 0),
            "total_tokens": raw_usage.get("total_tokens", 0),
        }

    return {
        "id": f"resp_{uuid.uuid4().hex[:24]}",
        "object": "response",
        "created_at": chat_response.get("created", 0),
        "model": chat_response.get("model", ""),
        "output": output,
        "output_text": text,
        "usage": usage,
    }


async def _stream_with_breaker(
    payload: dict,
    breaker: Any,
    llm_client: LLMClient,
    model: str,
):
    """Stream chat completion via OpenAI-compat /v1/chat/completions."""
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(llm_client.config.timeout)
        ) as client, client.stream(
            "POST",
            f"{llm_client.config.base_url}/chat/completions",
            json=payload,
            headers=llm_client.config.extra_headers or {},
        ) as response:
            if response.is_error:
                await response.aread()
                raise LLMUpstreamError(
                    response.status_code, upstream_error_message(response)
                )
            async for line in response.aiter_lines():
                if line.strip():
                    yield f"{line}\n\n"
        if breaker:
            breaker.record_success()
        audit_event(
            event_type="openai_proxy",
            action="chat_completion",
            resource_type="llm",
            resource_name=model,
            status="success",
            stream=True,
        )
    except Exception as e:
        client_error = isinstance(e, LLMUpstreamError) and e.status_code < 500
        if breaker:
            if client_error:
                breaker.record_success()  # the server answered
            else:
                breaker.record_failure(e)
        logger.error("Streaming error for model=%s: %s", model, e)
        audit_event(
            event_type="openai_proxy",
            action="chat_completion",
            resource_type="llm",
            resource_name=model,
            status="failed",
            error=str(e),
        )
        if isinstance(e, LLMUpstreamError):
            body = _upstream_error_body(e)
        else:
            body = {"error": {"message": str(e)}}
        yield f"data: {json.dumps(body)}\n\n"
        yield "data: [DONE]\n\n"
