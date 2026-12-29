"""Starts the gateway: python -m llm_gateway"""

import asyncio
import contextlib
import logging
import os
import sys
from collections.abc import Mapping
from pathlib import Path

import uvicorn

from llm_gateway.adapters.http_provider import HttpProvider, new_client
from llm_gateway.api import create_app
from llm_gateway.config import ConfigError, Settings, load_settings


def address(env: Mapping[str, str]) -> tuple[str, int]:
    port = env.get("GATEWAY_PORT") or "8200"
    if not (port.isascii() and port.isdecimal() and 1 <= int(port) <= 65535):
        raise ConfigError("GATEWAY_PORT must be a number from 1 to 65535")
    return env.get("GATEWAY_HOST") or "127.0.0.1", int(port)


async def _serve(settings: Settings, host: str, port: int) -> None:
    async with new_client() as client:
        app = create_app(settings, HttpProvider(client))
        # The gateway writes its own record for each request.
        await uvicorn.Server(uvicorn.Config(app, host=host, port=port, access_log=False)).serve()


def main() -> int:
    try:
        host, port = address(os.environ)
        path = Path(os.environ.get("GATEWAY_CONFIG") or "config/gateway.yaml")
        settings = load_settings(path, os.environ)
    except ConfigError as error:
        print(f"Cannot start: {error}", file=sys.stderr)
        return 2
    handler = logging.StreamHandler(sys.stdout)
    logger = logging.getLogger("llm_gateway")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    # Ctrl-C is the normal way to stop. The server has already shut down by then.
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve(settings, host, port))
    return 0


if __name__ == "__main__":
    sys.exit(main())
