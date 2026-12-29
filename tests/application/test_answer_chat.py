import pytest

from llm_gateway.application.answer_chat import Outcome, answer_chat
from llm_gateway.domain.results import Answer, Failure, FailureReason, Rejection
from llm_gateway.domain.routes import Provider, Route, Target

pytestmark = pytest.mark.anyio

TARGET = Target(Provider("local", "http://provider", None, external=False), "small", 60)
ROUTE = Route("extraction", (TARGET,), deadline_seconds=110)


class ScriptedProvider:
    def __init__(self, result):
        self.result = result
        self.limits = []

    async def complete(self, target, payload, timeout_seconds):
        self.limits.append(timeout_seconds)
        return self.result


async def run(result, route=ROUTE, clock=lambda: 0.0):
    provider = ScriptedProvider(result)
    return await answer_chat({}, route, provider, clock), provider


async def test_answer():
    answer = Answer({"choices": []}, None)
    ticks = iter([100.0, 100.25])
    outcome, provider = await run(answer, clock=lambda: next(ticks))
    assert outcome.outcome is Outcome.ANSWERED
    assert outcome.answer is answer
    assert provider.limits == [60]
    [attempt] = outcome.attempts
    assert (attempt.target, attempt.result, attempt.duration_ms) == (TARGET, "answer", 250)


@pytest.mark.parametrize("status", [401, 403, 404, 408, 429, 500, 503, 599])
async def test_provider_trouble_is_unavailable(status):
    outcome, _ = await run(Rejection(status, b"", None, retry_after=7))
    assert outcome.outcome is Outcome.UNAVAILABLE
    assert outcome.retry_after == 7
    assert outcome.rejection is None
    assert outcome.attempts[0].result == f"http_{status}"


@pytest.mark.parametrize("status", [400, 413, 422])
async def test_bad_request_is_rejected(status):
    rejection = Rejection(status, b"why", "text/plain", None)
    outcome, _ = await run(rejection)
    assert outcome.outcome is Outcome.REJECTED
    assert outcome.rejection is rejection


@pytest.mark.parametrize("reason", list(FailureReason))
async def test_failure_is_unavailable(reason):
    outcome, _ = await run(Failure(reason))
    assert outcome.outcome is Outcome.UNAVAILABLE
    assert outcome.attempts[0].result == reason.value


async def test_route_deadline_wins_over_a_longer_target_limit():
    route = Route("short", (TARGET,), deadline_seconds=10)
    outcome, provider = await run(Failure(FailureReason.TIMEOUT), route)
    assert provider.limits == [10]
    assert outcome.outcome is Outcome.DEADLINE_EXCEEDED
