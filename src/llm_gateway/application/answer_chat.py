"""Answers one chat request through a route."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from llm_gateway.application.ports import ChatProvider
from llm_gateway.domain.results import Answer, Failure, FailureReason, ProviderResult, Rejection
from llm_gateway.domain.routes import Route, Target

# These describe the provider, or our access to it, and not the application's request.
_PROVIDER_TROUBLE = frozenset({401, 403, 404, 408, 429})


class Outcome(StrEnum):
    ANSWERED = "answered"
    REJECTED = "rejected"
    UNAVAILABLE = "unavailable"
    DEADLINE_EXCEEDED = "deadline_exceeded"


@dataclass(frozen=True)
class Attempt:
    target: Target
    result: str
    duration_ms: float


@dataclass(frozen=True)
class ChatOutcome:
    outcome: Outcome
    attempts: tuple[Attempt, ...]
    answer: Answer | None = None
    rejection: Rejection | None = None
    retry_after: float | None = None


async def answer_chat(
    payload: dict[str, Any],
    route: Route,
    provider: ChatProvider,
    clock: Callable[[], float] = time.monotonic,
) -> ChatOutcome:
    target = route.targets[0]
    limit = min(target.timeout_seconds, route.deadline_seconds)
    started = clock()
    result = await provider.complete(target, payload, limit)
    attempts = (Attempt(target, _describe(result), (clock() - started) * 1000),)
    match result:
        case Answer():
            return ChatOutcome(Outcome.ANSWERED, attempts, answer=result)
        case Rejection(status=status) if status < 500 and status not in _PROVIDER_TROUBLE:
            return ChatOutcome(Outcome.REJECTED, attempts, rejection=result)
        case Rejection():
            return ChatOutcome(Outcome.UNAVAILABLE, attempts, retry_after=result.retry_after)
        case Failure(FailureReason.TIMEOUT) if limit == route.deadline_seconds:
            return ChatOutcome(Outcome.DEADLINE_EXCEEDED, attempts)
        case Failure():
            return ChatOutcome(Outcome.UNAVAILABLE, attempts)


def _describe(result: ProviderResult) -> str:
    match result:
        case Answer():
            return "answer"
        case Rejection(status=status):
            return f"http_{status}"
        case Failure(reason=reason):
            return reason.value
