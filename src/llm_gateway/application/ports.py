"""What the application needs from the outside world."""

from typing import Any, Protocol

from llm_gateway.domain.results import ProviderResult
from llm_gateway.domain.routes import Target


class ChatProvider(Protocol):
    async def complete(
        self, target: Target, payload: dict[str, Any], timeout_seconds: float
    ) -> ProviderResult:
        """Send one request and return within the time limit, whatever happens."""
        ...
