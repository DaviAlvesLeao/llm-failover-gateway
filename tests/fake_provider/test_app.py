import asyncio

import httpx
import pytest

from fake_provider.app import create_app

pytestmark = pytest.mark.anyio


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://fake") as client:
        yield client


async def behave(client, **behavior):
    response = await client.put("/control/behavior", json=behavior)
    assert response.status_code == 200, response.text


async def ask(client, text="hello"):
    body = {"model": "small", "messages": [{"role": "user", "content": text}]}
    return await client.post("/v1/chat/completions", json=body)


async def failures(client, texts):
    return {text for text in texts if (await ask(client, text)).status_code == 503}


async def test_ok_answers_like_openai(client):
    response = await ask(client)
    body = response.json()
    assert response.status_code == 200
    assert body["model"] == "small"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": '{"status":"ok"}'}
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"] == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


async def test_server_error(client):
    await behave(client, mode="server_error")
    assert (await ask(client)).status_code == 503


async def test_rate_limited(client):
    await behave(client, mode="rate_limited")
    response = await ask(client)
    assert response.status_code == 429
    assert "retry-after" not in response.headers
    await behave(client, mode="rate_limited", retry_after=7)
    assert (await ask(client)).headers["retry-after"] == "7"


async def test_hang_never_answers(client):
    await behave(client, mode="hang")
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.1):
            await ask(client)


@pytest.mark.parametrize(
    ("mode", "content", "finish_reason"),
    [
        ("empty", "", "stop"),
        ("truncated", '{"statu', "length"),
        ("wrong_schema", '{"unexpected":true}', "stop"),
        ("not_json", "Sure! Here is the answer.", "stop"),
    ],
)
async def test_unusable_answers(client, mode, content, finish_reason):
    await behave(client, mode=mode)
    response = await ask(client)
    choice = response.json()["choices"][0]
    assert response.status_code == 200
    assert choice["message"]["content"] == content
    assert choice["finish_reason"] == finish_reason


async def test_refusal(client):
    await behave(client, mode="refusal")
    message = (await ask(client)).json()["choices"][0]["message"]
    assert message["content"] is None
    assert message["refusal"]


async def test_rate_is_the_share_of_failures(client):
    await behave(client, mode="server_error", rate=0.2)
    failed = await failures(client, [str(i) for i in range(1000)])
    assert 150 <= len(failed) <= 250


async def test_same_seed_fails_the_same_requests_in_any_order(client):
    texts = [str(i) for i in range(100)]
    await behave(client, mode="server_error", rate=0.5, seed=3)
    first = await failures(client, texts)
    await client.post("/control/reset")
    await behave(client, mode="server_error", rate=0.5, seed=3)
    assert await failures(client, reversed(texts)) == first
    await client.post("/control/reset")
    await behave(client, mode="server_error", rate=0.5, seed=4)
    assert await failures(client, texts) != first


async def test_repeating_a_request_can_end_differently(client):
    await behave(client, mode="server_error", rate=0.5)
    assert {(await ask(client)).status_code for _ in range(50)} == {200, 503}


async def test_latency(client):
    await behave(client, latency_ms=50)
    started = asyncio.get_running_loop().time()
    await ask(client)
    assert asyncio.get_running_loop().time() - started >= 0.05


async def test_stats_and_reset(client):
    await ask(client)
    await behave(client, mode="empty")
    await ask(client)
    stats = await client.get("/control/stats")
    assert stats.json() == {"calls": 2, "by_mode": {"ok": 1, "empty": 1}}
    await client.post("/control/reset")
    assert (await client.get("/control/stats")).json() == {"calls": 0, "by_mode": {}}
    assert (await ask(client)).json()["choices"][0]["message"]["content"] == '{"status":"ok"}'


async def test_rejects_impossible_rate(client):
    response = await client.put("/control/behavior", json={"rate": 1.5})
    assert response.status_code == 422


async def test_health(client):
    assert (await client.get("/health")).status_code == 200
