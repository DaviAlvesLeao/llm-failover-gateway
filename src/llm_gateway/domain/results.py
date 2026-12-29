"""What can come back from a provider."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


@dataclass(frozen=True)
class Answer:
    """A response in the OpenAI format. Its content may still be useless."""

    body: dict[str, Any]
    routed_via: str | None


@dataclass(frozen=True)
class Rejection:
    """An HTTP error sent by the provider."""

    status: int
    body: bytes
    content_type: str | None
    retry_after: float | None


class FailureReason(StrEnum):
    CONNECTION = "connection"
    TIMEOUT = "timeout"
    MALFORMED = "malformed"


@dataclass(frozen=True)
class Failure:
    """No usable HTTP response."""

    reason: FailureReason


ProviderResult = Answer | Rejection | Failure
