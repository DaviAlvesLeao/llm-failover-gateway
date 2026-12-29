"""JSON without NaN and infinity, which Python accepts but the standard forbids."""

import json
import math
from typing import Any


def loads(data: bytes) -> Any:
    """Raise ValueError for anything that could not be sent on as valid JSON."""
    try:
        return json.loads(data, parse_constant=_refuse, parse_float=_finite)
    except RecursionError:
        raise ValueError("too deeply nested") from None


def dumps(value: Any) -> bytes:
    # Escaping everything outside ASCII keeps lone surrogates from breaking the encoding.
    return json.dumps(value, allow_nan=False, separators=(",", ":")).encode()


def _refuse(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _finite(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("number out of range")
    return number
