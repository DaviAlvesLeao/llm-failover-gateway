"""Talks to any provider that follows the OpenAI chat format."""

import asyncio
import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from llm_gateway import strict_json
from llm_gateway.domain.results import (
    Answer,
    Failure,
    FailureReason,
    ProviderResult,
    Rejection,
)
from llm_gateway.domain.routes import Target


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        follow_redirects=False,
        # Proxy variables could silently send local requests to another machine.
        trust_env=False,
        # HttpProvider limits the whole call. These would restart on every chunk.
        timeout=None,
        # A stuck provider must not use up the connections of a healthy one.
        limits=httpx.Limits(max_connections=None, max_keepalive_connections=20),
    )


class HttpProvider:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def complete(
        self, target: Target, payload: dict[str, Any], timeout_seconds: float
    ) -> ProviderResult:
        headers = {"Content-Type": "application/json"}
        if target.provider.api_key:
            headers["Authorization"] = f"Bearer {target.provider.api_key}"
        try:
            async with asyncio.timeout(timeout_seconds):
                response = await self._client.post(
                    f"{target.provider.base_url}/chat/completions",
                    content=strict_json.dumps(payload | {"model": target.model}),
                    headers=headers,
                )
        except TimeoutError:
            return Failure(FailureReason.TIMEOUT)
        except httpx.DecodingError:
            return Failure(FailureReason.MALFORMED)
        except httpx.RequestError:
            return Failure(FailureReason.CONNECTION)
        if response.status_code >= 400:
            return _rejection(response, target.provider.api_key)
        return _answer(response)


def _answer(response: httpx.Response) -> Answer | Failure:
    try:
        body = strict_json.loads(response.content)
        is_completion = isinstance(body["choices"][0]["message"], dict)
    except (ValueError, LookupError, TypeError):
        is_completion = False
    if response.status_code != 200 or not is_completion:
        return Failure(FailureReason.MALFORMED)
    routed_via = response.headers.get("X-Routed-Via", "")
    return Answer(body, routed_via if routed_via.isascii() and routed_via else None)


def _rejection(response: httpx.Response, api_key: str | None) -> Rejection:
    body = response.content
    if api_key:
        body = body.replace(api_key.encode(), b"[redacted]")
    return Rejection(
        status=response.status_code,
        body=body,
        content_type=response.headers.get("Content-Type"),
        retry_after=_retry_after(response.headers.get("Retry-After", "")),
    )


def _retry_after(value: str) -> float | None:
    """Seconds to wait. The header can hold a number or a date."""
    if value.isascii() and value.isdecimal():
        seconds = float(value)
        return seconds if math.isfinite(seconds) else None
    try:
        moment = parsedate_to_datetime(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - datetime.now(UTC)).total_seconds())
