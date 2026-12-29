"""Starts the fake provider: python -m fake_provider"""

import os
from collections.abc import Mapping

import uvicorn

from fake_provider.app import create_app


def address(env: Mapping[str, str]) -> tuple[str, int]:
    return env.get("FAKE_HOST") or "127.0.0.1", int(env.get("FAKE_PORT") or 8201)


if __name__ == "__main__":
    host, port = address(os.environ)
    uvicorn.run(create_app(), host=host, port=port, access_log=False)
