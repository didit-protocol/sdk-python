"""Canonical JSON, the string ``X-Signature-V2`` signs (docs/DESIGN.md section 9.2).

It is exactly ``json.dumps(shorten_floats(value), sort_keys=True,
separators=(",", ":"), ensure_ascii=False)``, the backend's own serialisation.
"""

from __future__ import annotations

import json
import math
from typing import Any, cast

from .._exceptions import WebhookVerificationError

__all__ = ["canonical_json", "parse_body", "shorten_floats"]


_PASSTHROUGH_TYPES: frozenset[type[object]] = frozenset({str, int, bool, type(None)})


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("JSON number exceeds the finite float range")
    return value


_JSON_DECODER = json.JSONDecoder(parse_constant=_reject_constant, parse_float=_finite_float)
_CANONICAL_ENCODER = json.JSONEncoder(
    sort_keys=True,
    separators=(",", ":"),
    ensure_ascii=False,
    allow_nan=False,
)


def shorten_floats(value: object) -> object:
    """Write floats with an integral value as integers (``87.0`` -> ``87``), recursively."""
    vtype = type(value)
    if vtype in _PASSTHROUGH_TYPES:
        return value
    if vtype is float:
        f = cast("float", value)
        return int(f) if f.is_integer() else f
    if vtype is dict:
        mapping = cast("dict[str, object]", value)
        out_dict: dict[str, object] | None = None
        for k, v in mapping.items():
            if type(v) in _PASSTHROUGH_TYPES:
                if out_dict is not None:
                    out_dict[k] = v
                continue
            shortened = shorten_floats(v)
            if out_dict is not None:
                out_dict[k] = shortened
            elif shortened is not v:
                out_dict = {}
                for prev_k, prev_v in mapping.items():
                    if prev_k == k:
                        break
                    out_dict[prev_k] = prev_v
                out_dict[k] = shortened
        return mapping if out_dict is None else out_dict
    if vtype is list:
        items = cast("list[object]", value)
        for idx, v in enumerate(items):
            if type(v) in _PASSTHROUGH_TYPES:
                continue
            shortened = shorten_floats(v)
            if shortened is not v:
                out_list: list[object] = items[:idx]
                out_list.append(shortened)
                out_list.extend(shorten_floats(rest) for rest in items[idx + 1 :])
                return out_list
        return items
    if isinstance(value, dict):
        return {k: shorten_floats(v) for k, v in cast("dict[str, object]", value).items()}
    if isinstance(value, list):
        return [shorten_floats(v) for v in cast("list[object]", value)]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def canonical_json(value: object) -> str:
    """The canonical JSON text of a parsed webhook body."""
    try:
        return _CANONICAL_ENCODER.encode(shorten_floats(value))
    except (TypeError, ValueError, RecursionError) as exc:
        raise WebhookVerificationError(
            "invalid_payload", "The webhook payload is not JSON data Didit sends."
        ) from exc


def parse_body(raw: bytes) -> dict[str, Any]:
    """Parse a webhook body strictly: UTF-8, standard JSON (no ``NaN``), an object."""
    try:
        text = raw.decode("utf-8")
        value = _JSON_DECODER.decode(text)
    except (
        UnicodeDecodeError,
        ValueError,
        RecursionError,
    ) as exc:  # RecursionError: absurd nesting
        raise WebhookVerificationError(
            "invalid_payload", "The webhook body is not valid JSON."
        ) from exc
    if not isinstance(value, dict):
        raise WebhookVerificationError("invalid_payload", "The webhook body is not a JSON object.")
    return cast("dict[str, Any]", value)
