"""A model provider that fails on demand, so failures can be repeated for free.

It has no login and must never be reachable from other machines.
"""

import asyncio
import hashlib
import json
from collections import Counter
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field


class Mode(StrEnum):
    OK = "ok"
    SERVER_ERROR = "server_error"
    RATE_LIMITED = "rate_limited"
    HANG = "hang"
    EMPTY = "empty"
    TRUNCATED = "truncated"
    WRONG_SCHEMA = "wrong_schema"
    NOT_JSON = "not_json"
    REFUSAL = "refusal"


class Behavior(BaseModel):
    mode: Mode = Mode.OK
    rate: float = Field(default=1.0, ge=0, le=1)
    """Share of requests that suffer the failure. The others are answered normally."""
    seed: int = 0
    latency_ms: int = Field(default=0, ge=0)
    retry_after: int | None = Field(default=None, ge=0)
    content: str = '{"status":"ok"}'


def create_app(name: str = "fake") -> FastAPI:
    app = FastAPI(title=f"Fake provider: {name}")
    behavior = Behavior()
    calls: Counter[Mode] = Counter()
    seen: Counter[str] = Counter()
    app.state.last_request = None

    @app.post("/v1/chat/completions")
    async def chat(request: Request) -> Response:
        body = await request.json()
        app.state.last_request = body
        current = behavior
        mode = _pick_mode(current, body, seen)
        calls[mode] += 1
        if mode is Mode.HANG:
            while (await request.receive())["type"] != "http.disconnect":
                pass
            return Response(status_code=499)
        await asyncio.sleep(current.latency_ms / 1000)
        if mode is Mode.SERVER_ERROR:
            return _error(503, "The server is overloaded.")
        if mode is Mode.RATE_LIMITED:
            headers = {}
            if current.retry_after is not None:
                headers["Retry-After"] = str(current.retry_after)
            return _error(429, "The quota is exhausted.", headers)
        return JSONResponse(_completion(name, body.get("model"), mode, current.content))

    @app.put("/control/behavior")
    async def set_behavior(new: Behavior) -> Behavior:
        nonlocal behavior
        behavior = new
        return behavior

    @app.post("/control/reset", status_code=204)
    async def reset() -> None:
        nonlocal behavior
        behavior = Behavior()
        calls.clear()
        seen.clear()
        app.state.last_request = None

    @app.get("/control/stats")
    async def stats() -> dict[str, Any]:
        return {"calls": calls.total(), "by_mode": dict(calls)}

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def _pick_mode(behavior: Behavior, body: Any, seen: Counter[str]) -> Mode:
    """Depends on the request and on how many times it came, never on arrival order."""
    text = json.dumps(body, sort_keys=True)
    request_id = hashlib.sha256(text.encode()).hexdigest()
    seen[request_id] += 1
    digest = hashlib.sha256(f"{behavior.seed}:{request_id}:{seen[request_id]}".encode()).digest()
    chance = int.from_bytes(digest[:8]) / 2**64
    return behavior.mode if chance < behavior.rate else Mode.OK


def _error(status: int, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    body = {"error": {"message": message, "type": "fake_failure", "code": None}}
    return JSONResponse(body, status_code=status, headers=headers)


def _completion(name: str, model: Any, mode: Mode, content: str) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    finish_reason = "stop"
    match mode:
        case Mode.EMPTY:
            message["content"] = ""
        case Mode.TRUNCATED:
            message["content"] = content[: len(content) // 2]
            finish_reason = "length"
        case Mode.WRONG_SCHEMA:
            message["content"] = '{"unexpected":true}'
        case Mode.NOT_JSON:
            message["content"] = "Sure! Here is the answer."
        case Mode.REFUSAL:
            message |= {"content": None, "refusal": "I can't help with that."}
    return {
        "id": f"chatcmpl-{name}",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
