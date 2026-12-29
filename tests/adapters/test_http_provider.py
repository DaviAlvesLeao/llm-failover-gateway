import asyncio
import copy
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from fake_provider.app import create_app
from llm_gateway.adapters.http_provider import HttpProvider, new_client
from llm_gateway.domain.results import Answer, Failure, FailureReason, Rejection
from llm_gateway.domain.routes import Provider, Target

pytestmark = pytest.mark.anyio

COMPLETION = {"choices": [{"message": {"role": "assistant", "content": "hi"}}], "extra": 1}
PAYLOAD = {"model": "my-route", "messages": [], "tools": [{"type": "function"}]}
MALFORMED = Failure(FailureReason.MALFORMED)


def target(base_url="http://provider/v1", api_key=None):
    return Target(Provider("local", base_url, api_key, external=False), "small", 60)


async def complete(handler, to=None):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await HttpProvider(client).complete(to or target(), PAYLOAD, 5)


@asynccontextmanager
async def raw_server(handle):
    """A real socket, for behavior that a mocked transport would hide."""
    paths = []

    async def serve(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        paths.append(head.split()[1].decode())
        try:
            await handle(writer)
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1", paths
    finally:
        server.close()


async def test_returns_answer():
    def handler(request):
        return httpx.Response(200, json=COMPLETION, headers={"X-Routed-Via": "groq/llama"})

    assert await complete(handler) == Answer(COMPLETION, routed_via="groq/llama")


async def test_sends_target_model_and_key():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=COMPLETION)

    before = copy.deepcopy(PAYLOAD)
    await complete(handler, target(api_key="provider-key"))
    await complete(handler)
    assert str(requests[0].url) == "http://provider/v1/chat/completions"
    assert json.loads(requests[0].content) == PAYLOAD | {"model": "small"}
    assert requests[0].headers["authorization"] == "Bearer provider-key"
    assert "authorization" not in requests[1].headers
    assert before == PAYLOAD


async def test_connection_refused():
    async with raw_server(None) as (url, _):
        pass
    async with new_client() as client:
        result = await HttpProvider(client).complete(target(url), PAYLOAD, 5)
    assert result == Failure(FailureReason.CONNECTION)


async def test_hanging_provider():
    fake = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fake), base_url="http://provider"
    ) as client:
        await client.put("/control/behavior", json={"mode": "hang"})
        result = await HttpProvider(client).complete(target(), PAYLOAD, 0.05)
    assert result == Failure(FailureReason.TIMEOUT)


async def test_slow_drip_still_times_out():
    async def drip(writer):
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
        for _ in range(1000):
            writer.write(b" ")
            await writer.drain()
            await asyncio.sleep(0.02)

    async with raw_server(drip) as (url, _), new_client() as client:
        async with asyncio.timeout(1):
            result = await HttpProvider(client).complete(target(url), PAYLOAD, 0.1)
    assert result == Failure(FailureReason.TIMEOUT)


async def test_redirect_is_not_followed():
    async def redirect(writer):
        writer.write(b"HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()

    async with raw_server(redirect) as (url, paths), new_client() as client:
        result = await HttpProvider(client).complete(target(url), PAYLOAD, 5)
    assert result == MALFORMED
    assert paths == ["/v1/chat/completions"]


@pytest.mark.parametrize(
    "body",
    [
        b"<html>Welcome</html>",
        b"[]",
        b'{"choices":[]}',
        b'{"choices":[{"message":null}]}',
        b'{"choices":[{"message":{"content":"x"},"score":NaN}]}',
        b'{"choices":[{"message":{"content":"x"},"score":1e999}]}',
        b"[" * 100_000,
        b"\xff\xfe\xfa",
    ],
    ids=["html", "list", "no-choices", "no-message", "nan", "overflow", "nested", "not-text"],
)
async def test_unexpected_bodies_are_malformed(body):
    assert await complete(lambda request: httpx.Response(200, content=body)) == MALFORMED


async def test_other_success_status_is_malformed():
    assert await complete(lambda request: httpx.Response(202, json=COMPLETION)) == MALFORMED


async def test_broken_compression_is_malformed():
    def handler(request):
        return httpx.Response(200, content=b"nope", headers={"Content-Encoding": "gzip"})

    assert await complete(handler) == MALFORMED


async def test_rejection_keeps_details():
    def handler(request):
        return httpx.Response(429, json={"error": "quota"}, headers={"Retry-After": "7"})

    result = await complete(handler)
    assert result == Rejection(429, b'{"error":"quota"}', "application/json", retry_after=7)


async def test_retry_after_as_a_date():
    soon = format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)
    result = await complete(lambda r: httpx.Response(503, headers={"Retry-After": soon}))
    assert 55 <= result.retry_after <= 60


@pytest.mark.parametrize("value", ["soon", "-5", "nan", "9" * 400, ""])
async def test_useless_retry_after_is_ignored(value):
    result = await complete(lambda r: httpx.Response(503, headers={"Retry-After": value}))
    assert result.retry_after is None


async def test_provider_key_is_redacted():
    def handler(request):
        return httpx.Response(400, content=b"bad key provider-key")

    result = await complete(handler, target(api_key="provider-key"))
    assert result.body == b"bad key [redacted]"
    assert "provider-key" not in repr(result)


async def test_absurd_retry_after_date_is_ignored():
    value = "Mon, 01 Jan 2029 00:00:00 +99999999999999"
    result = await complete(lambda r: httpx.Response(503, headers={"Retry-After": value}))
    assert result.retry_after is None


async def test_strange_content_type_is_dropped():
    def handler(request):
        return httpx.Response(400, headers={"Content-Type": "text/日本".encode()})

    assert (await complete(handler)).content_type is None


async def test_cookies_are_not_kept():
    heads = []

    async def serve(reader, writer):
        heads.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 503 Busy\r\nSet-Cookie: sid=secret\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
    async with new_client() as client:
        for _ in range(2):
            await HttpProvider(client).complete(target(url), PAYLOAD, 5)
    server.close()
    assert len(heads) == 2
    assert b"cookie" not in heads[1].lower()


async def test_proxy_variables_are_ignored(monkeypatch):
    async def busy(writer):
        writer.write(b"HTTP/1.1 503 Busy\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()

    async with raw_server(busy) as (proxy, seen_by_proxy), raw_server(busy) as (url, seen):
        monkeypatch.setenv("HTTP_PROXY", proxy.removesuffix("/v1"))
        monkeypatch.setenv("NO_PROXY", "")
        async with new_client() as client:
            await HttpProvider(client).complete(target(url), PAYLOAD, 5)
    assert seen == ["/v1/chat/completions"]
    assert seen_by_proxy == []
