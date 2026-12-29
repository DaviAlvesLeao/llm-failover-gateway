"""Where a request can go. Applications ask for a route, never for a model."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    api_key: str | None = field(repr=False)
    external: bool
    """Whether requests leave this machine or network."""


@dataclass(frozen=True)
class Target:
    provider: Provider
    model: str
    timeout_seconds: float


@dataclass(frozen=True)
class Route:
    name: str
    targets: tuple[Target, ...]
    deadline_seconds: float
