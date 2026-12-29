import json
import logging

import httpx
import pytest

from fake_provider.app import create_app as create_fake
from llm_gateway.adapters.http_provider import HttpProvider
from llm_gateway.api import create_app
from llm_gateway.config import Settings
from llm_gateway.domain.routes import Provider, Route, Target

pytestmark = pytest.mark.anyio

MESSAGES = [{"role": "user", "content": "PROMPT-MARK"}]
CHAT = {"model": "extraction", "messages": MESSAGES}
AUTH = {"Authorization": "Bearer APP-KEY-MARK"}


class Stack:
    """The gateway in front of a fake provider."""

    def __init__(self, gateway, fake, fake_app):
        self.gateway, self.fake, self.fake_app = gateway, fake, fake_app

    async def chat(self, body=CHAT, headers=AUTH):
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return await self.gateway.post("/v1/chat/completions", content=content, headers=headers)

    async def behave(self, **behavior):
        assert (await self.fake.put("/control/behavior", json=behavior)).status_code == 200

    async def calls(self):
        return (await self.fake.get("/control/stats")).json()["calls"]


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def settings(deadline=5.0, timeout=5.0):
    provider = Provider("local", "http://provider/v1", "PROVIDER-KEY-MARK", external=False)
    route = Route("extraction", (Target(provider, "small", timeout),), deadline)
    return Settings({"extraction": route}, {"desk": "APP-KEY-MARK", "other": "second"})


@pytest.fixture
async def stack():
    fake_app = create_fake()
    fake = client(fake_app)
    gateway = client(create_app(settings(), HttpProvider(fake)))
    async with fake, gateway:
        yield Stack(gateway, fake, fake_app)


def error_code(response):
    error = response.json()["error"]
    assert error["message"]
    assert error["type"]
    return error["code"]


async def test_chat_round_trip(stack):
    response = await stack.chat()
    body = response.json()
    assert response.status_code == 200
    assert body["model"] == "small"
    assert body["choices"][0]["message"]["content"] == '{"status":"ok"}'
    assert response.headers["x-gateway-provider"] == "local"
    assert response.headers["x-gateway-model"] == "small"
    assert response.headers["x-gateway-attempts"] == "1"
    assert response.headers["x-request-id"]
    again = await stack.chat(headers=AUTH | {"X-Request-Id": "mine"})
    assert again.headers["x-request-id"] not in ("mine", response.headers["x-request-id"])


async def test_unknown_fields_reach_the_provider(stack):
    extra = {
        "temperature": 0.3,
        "stream": False,
        "tools": [{"type": "function", "function": {"name": "find", "parameters": {}}}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "é \ud800"}},
        "made_up": [1, None, {"a": 10**30}],
    }
    assert (await stack.chat(CHAT | extra)).status_code == 200
    assert stack.fake_app.state.last_request == CHAT | extra | {"model": "small"}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Bearer "},
        {"Authorization": "APP-KEY-MARK"},
        {"Authorization": "Basic APP-KEY-MARK"},
        {"Authorization": "Bearer é".encode()},
    ],
)
async def test_missing_or_wrong_key(stack, headers):
    response = await stack.chat(headers=headers)
    assert response.status_code == 401
    assert error_code(response) == "invalid_api_key"
    assert await stack.calls() == 0


async def test_every_app_key_works(stack):
    assert (await stack.chat(headers={"Authorization": "bearer second"})).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        b"[]",
        b"",
        b"hello",
        b"\xff",
        b'{"model":"extraction","top_p":NaN}',
        b'{"model":"extraction","top_p":1e999}',
        b'{"messages":[]}',
        b'{"model":7}',
        b"[" * 100_000,
    ],
    ids=["list", "empty", "text", "bytes", "nan", "overflow", "no-model", "number", "nested"],
)
async def test_bad_bodies(stack, body):
    response = await stack.chat(body)
    assert response.status_code == 400
    assert error_code(response) == "invalid_request"
    assert await stack.calls() == 0


async def test_streaming_is_refused(stack):
    response = await stack.chat(CHAT | {"stream": True})
    assert response.status_code == 400
    assert error_code(response) == "streaming_not_supported"
    assert await stack.calls() == 0


async def test_unknown_route(stack):
    response = await stack.chat(CHAT | {"model": "qwen"})
    assert response.status_code == 404
    assert error_code(response) == "route_not_found"
    assert response.headers["x-request-id"]
    assert response.headers["x-gateway-attempts"] == "0"
    assert await stack.calls() == 0


async def test_provider_failure_becomes_503(stack):
    await stack.behave(mode="rate_limited", retry_after=7)
    response = await stack.chat()
    assert response.status_code == 503
    assert error_code(response) == "providers_unavailable"
    assert response.headers["retry-after"] == "7"
    assert "x-gateway-provider" not in response.headers


async def gateway_answering(response):
    transport = httpx.MockTransport(lambda request: response)
    provider = httpx.AsyncClient(transport=transport)
    gateway = client(create_app(settings(), HttpProvider(provider)))
    async with provider, gateway:
        return await gateway.post("/v1/chat/completions", json=CHAT, headers=AUTH)


async def test_provider_401_becomes_503():
    response = await gateway_answering(httpx.Response(401, json={"error": "bad key"}))
    assert response.status_code == 503
    assert "bad key" not in response.text


async def test_rejected_request_keeps_status_and_body():
    response = await gateway_answering(httpx.Response(422, json={"error": "too long"}))
    assert response.status_code == 422
    assert response.json() == {"error": "too long"}
    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-gateway-provider"] == "local"


async def test_routed_via_is_passed_on():
    completion = {"choices": [{"message": {"content": "hi"}}], "usage": "unknown"}
    upstream = httpx.Response(200, json=completion, headers={"X-Routed-Via": "groq/llama"})
    assert (await gateway_answering(upstream)).headers["x-routed-via"] == "groq/llama"


async def test_deadline_becomes_504():
    async with client(create_fake()) as fake:
        await fake.put("/control/behavior", json={"mode": "hang"})
        async with client(create_app(settings(deadline=0.05), HttpProvider(fake))) as gateway:
            response = await gateway.post("/v1/chat/completions", json=CHAT, headers=AUTH)
    assert response.status_code == 504
    assert error_code(response) == "deadline_exceeded"


async def test_models_lists_routes(stack):
    assert (await stack.gateway.get("/v1/models")).status_code == 401
    body = (await stack.gateway.get("/v1/models", headers=AUTH)).json()
    assert body["object"] == "list"
    assert [model["id"] for model in body["data"]] == ["extraction"]


async def test_health_needs_no_key(stack):
    assert (await stack.gateway.get("/health")).status_code == 200
    assert await stack.calls() == 0


def records(caplog):
    return [json.loads(r.message) for r in caplog.records if r.name == "llm_gateway.requests"]


async def test_one_log_record_per_request(stack, caplog):
    caplog.set_level(logging.INFO)
    response = await stack.chat()
    [record] = records(caplog)
    [attempt] = record.pop("attempts")
    assert record.pop("duration_ms") >= 0
    assert attempt.pop("duration_ms") >= 0
    assert attempt == {"provider": "local", "model": "small", "result": "answer"}
    assert record == {
        "request_id": response.headers["x-request-id"],
        "app": "desk",
        "route": "extraction",
        "outcome": "answered",
        "status": 200,
        "prompt_tokens": 10,
        "completion_tokens": 5,
    }


async def test_log_has_no_content_or_keys(stack, caplog):
    caplog.set_level(logging.DEBUG)
    await stack.behave(content="ANSWER-MARK")
    await stack.chat()
    await stack.chat(CHAT | {"model": "ROUTE-MARK"})
    await stack.chat(headers={"Authorization": "Bearer WRONG-KEY-MARK"})
    await stack.chat(b"BODY-MARK")
    await stack.behave(mode="server_error")
    await stack.chat()
    outcomes = [record["outcome"] for record in records(caplog)]
    assert outcomes == [
        "answered",
        "route_not_found",
        "invalid_api_key",
        "invalid_request",
        "unavailable",
    ]
    assert "MARK" not in caplog.text


async def test_unexpected_error_keeps_the_format_and_the_log(caplog):
    class Broken:
        async def complete(self, target, payload, timeout_seconds):
            raise RuntimeError("SECRET-MARK")

    caplog.set_level(logging.INFO)
    async with client(create_app(settings(), Broken())) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=AUTH)
    assert response.status_code == 500
    assert error_code(response) == "internal_error"
    [record] = records(caplog)
    assert record["request_id"] == response.headers["x-request-id"]
    assert record["outcome"] == "internal_error"
    assert record["error"] == "RuntimeError"
    assert "MARK" not in caplog.text + response.text
