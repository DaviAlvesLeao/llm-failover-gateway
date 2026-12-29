"""The HTTP side of the gateway, in the OpenAI format."""

import json
import logging
import math
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request, Response

from llm_gateway import strict_json
from llm_gateway.application.answer_chat import Attempt, ChatOutcome, Outcome, answer_chat
from llm_gateway.application.ports import ChatProvider
from llm_gateway.config import Settings
from llm_gateway.domain.routes import Route

_requests = logging.getLogger("llm_gateway.requests")


@dataclass
class _Record:
    """What is known about a request. Never holds its content or any key."""

    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started: float = field(default_factory=time.monotonic)
    app: str | None = None
    route: str | None = None
    outcome: str | None = None
    attempts: tuple[Attempt, ...] = ()
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    error: str | None = None

    def write(self, status: int) -> None:
        record = {
            "request_id": self.request_id,
            "app": self.app,
            "route": self.route,
            "outcome": self.outcome,
            "status": status,
            "attempts": [
                {
                    "provider": attempt.target.provider.name,
                    "model": attempt.target.model,
                    "result": attempt.result,
                    "duration_ms": round(attempt.duration_ms, 1),
                }
                for attempt in self.attempts
            ],
            "duration_ms": round((time.monotonic() - self.started) * 1000, 1),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
        }
        if self.error:
            record["error"] = self.error
        _requests.info(json.dumps(record))


class _GatewayError(Exception):
    def __init__(
        self, status: int, code: str, message: str, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.retry_after = retry_after

    def response(self) -> Response:
        kind = "invalid_request_error" if self.status < 500 else "gateway_error"
        body = {"error": {"message": self.message, "type": kind, "code": self.code}}
        headers = {}
        if self.retry_after is not None:
            headers["Retry-After"] = str(math.ceil(self.retry_after))
        return _json(body, self.status, headers)


def create_app(settings: Settings, provider: ChatProvider) -> FastAPI:
    app = FastAPI(title="LLM Failover Gateway")

    @app.post("/v1/chat/completions")
    async def chat(request: Request) -> Response:
        record = _Record()
        try:
            record.app = _identify(request, settings)
            payload = _read(await request.body())
            route = _find_route(payload, settings)
            record.route = route.name
            result = await answer_chat(payload, route, provider)
            record.outcome, record.attempts = result.outcome.value, result.attempts
            response = _respond(result, record)
        except _GatewayError as error:
            record.outcome = record.outcome or error.code
            response = error.response()
        except Exception as error:
            # Only the type is recorded: the message could quote the request.
            record.outcome, record.error = "internal_error", type(error).__name__
            response = _GatewayError(500, "internal_error", "The gateway failed.").response()
        response.headers["X-Request-Id"] = record.request_id
        response.headers["X-Gateway-Attempts"] = str(len(record.attempts))
        record.write(response.status_code)
        return response

    @app.get("/v1/models")
    async def models(request: Request) -> Response:
        try:
            _identify(request, settings)
        except _GatewayError as error:
            return error.response()
        data = [
            {"id": name, "object": "model", "created": 0, "owned_by": "gateway"}
            for name in settings.routes
        ]
        return _json({"object": "list", "data": data})

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def _identify(request: Request, settings: Settings) -> str:
    scheme, _, key = request.headers.get("Authorization", "").partition(" ")
    found = None
    if scheme.lower() == "bearer":
        for name, expected in settings.app_keys.items():
            if secrets.compare_digest(key.encode(), expected.encode()):
                found = name
    if found is None:
        raise _GatewayError(401, "invalid_api_key", "The API key is missing or wrong.")
    return found


def _read(body: bytes) -> dict[str, Any]:
    try:
        payload = strict_json.loads(body)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise _GatewayError(400, "invalid_request", "The body must be a valid JSON object.")
    if payload.get("stream") is True:
        raise _GatewayError(
            400, "streaming_not_supported", "Streaming is not supported. Remove 'stream'."
        )
    return payload


def _find_route(payload: dict[str, Any], settings: Settings) -> Route:
    name = payload.get("model")
    if not isinstance(name, str):
        raise _GatewayError(400, "invalid_request", "'model' must be the name of a route.")
    route = settings.routes.get(name)
    if route is None:
        raise _GatewayError(
            404, "route_not_found", "'model' is not a known route. See GET /v1/models."
        )
    return route


def _respond(result: ChatOutcome, record: _Record) -> Response:
    match result.outcome:
        case Outcome.ANSWERED:
            record.prompt_tokens = _tokens(result.answer.body, "prompt_tokens")
            record.completion_tokens = _tokens(result.answer.body, "completion_tokens")
            headers = _origin(result)
            if result.answer.routed_via:
                headers["X-Routed-Via"] = result.answer.routed_via
            return _json(result.answer.body, headers=headers)
        case Outcome.REJECTED:
            return Response(
                result.rejection.body,
                result.rejection.status,
                _origin(result),
                result.rejection.content_type,
            )
        case Outcome.DEADLINE_EXCEEDED:
            raise _GatewayError(504, "deadline_exceeded", "No provider answered in time.")
        case Outcome.UNAVAILABLE:
            raise _GatewayError(
                503, "providers_unavailable", "No provider could answer.", result.retry_after
            )


def _origin(result: ChatOutcome) -> dict[str, str]:
    target = result.attempts[-1].target
    return {"X-Gateway-Provider": target.provider.name, "X-Gateway-Model": target.model}


def _tokens(body: dict[str, Any], name: str) -> int | None:
    usage = body.get("usage")
    value = usage.get(name) if isinstance(usage, dict) else None
    return value if isinstance(value, int) else None


def _json(body: Any, status: int = 200, headers: dict[str, str] | None = None) -> Response:
    return Response(strict_json.dumps(body), status, headers, "application/json")
