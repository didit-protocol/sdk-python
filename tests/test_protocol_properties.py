"""Protocol properties against independent oracles and finite exhaustive domains."""

from __future__ import annotations

import hmac
import json
from unittest.mock import patch

import httpx
import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from didit import APIStatusError, WebhookVerificationError, webhooks
from didit._base_client import retry_delay, should_retry_status
from didit._models import BaseModel, validate_response
from didit.webhooks._verify import _matches
from tests.mock_api import API_KEY, MockAPI


@given(st.binary(), st.binary(min_size=1, max_size=100))
def test_binary_mac(message: bytes, key: bytes) -> None:
    digest = hmac.digest(key, message, "sha256").hex()
    with patch("hmac.compare_digest", wraps=hmac.compare_digest) as compare:
        assert _matches(message, [key], [digest])
        compare.assert_called_once_with(digest, digest)
    if message:
        altered = bytes([message[0] ^ 1]) + message[1:]
        assert not _matches(altered, [key], [digest])


def flips(value: bytes) -> list[bytes]:
    return [
        value[:i] + bytes([b ^ (1 << bit)]) + value[i + 1 :]
        for i, b in enumerate(value)
        for bit in range(8)
    ]


def test_every_single_bit_in_one_signed_delivery() -> None:
    key = b"synthetic"
    body = b'{"timestamp":1}'
    mac = hmac.digest(key, body, "sha256")
    header = {"X-Signature": mac.hex()}
    with patch("didit.webhooks._verify.time.time", return_value=1):
        assert webhooks.verify(body, header, key.decode()).body_authenticated
        for altered in flips(body):
            with pytest.raises(WebhookVerificationError):
                webhooks.verify(altered, header, key.decode())
        for altered in flips(mac):
            with pytest.raises(WebhookVerificationError, match="signature"):
                webhooks.verify(body, {"X-Signature": altered.hex()}, key.decode())
        for altered in flips(key):
            assert not _matches(body, [altered], [mac.hex()])


@given(st.text(), st.integers(0, 10**6))
def test_unicode_delivery_and_replay_edges(text: str, tolerance: int) -> None:
    ts = 2_000_000
    body = json.dumps({"extra": text, "timestamp": ts}, ensure_ascii=False).encode()
    canonical = json.dumps(
        json.loads(body), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    for name, message in (("X-Signature", body), ("X-Signature-V2", canonical)):
        header = {name: hmac.digest(b"k", message, "sha256").hex(), "X-Timestamp": str(ts)}
        for sign in (-1, 1):
            with patch("didit.webhooks._verify.time.time", return_value=ts + sign * tolerance):
                assert webhooks.verify(body, header, "k", tolerance=tolerance).body_authenticated
            with (
                patch("didit.webhooks._verify.time.time", return_value=ts + sign * (tolerance + 1)),
                pytest.raises(WebhookVerificationError) as exc,
            ):
                webhooks.verify(body, header, "k", tolerance=tolerance)
            assert exc.value.reason == "timestamp_out_of_tolerance"


@given(st.text())
def test_malformed_timestamp(value: str) -> None:
    # A non-decimal prefix invalidates the timestamp regardless of the suffix.
    with pytest.raises(WebhookVerificationError) as exc:
        webhooks.verify(b'{"timestamp":1}', {"X-Timestamp": "!" + value}, "k")
    assert exc.value.reason == "timestamp_mismatch"


@given(st.integers(min_value=0))
@example(1024)
def test_backoff_ceiling(attempt: int) -> None:
    ceiling = (0.5, 1.0, 2.0, 4.0, 8.0)[min(attempt, 4)]
    assert 0 <= retry_delay(attempt, None) <= ceiling
    with patch("didit._base_client.random.uniform", side_effect=lambda low, high: high):
        assert retry_delay(attempt, None) == ceiling
        assert ceiling <= retry_delay(attempt + 1, None) <= 8


def test_retry_status_matrix() -> None:
    for method in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS", "POST", "PATCH"):
        for keyed in (False, True):
            for status in range(400, 600):
                safe = keyed or method not in {"POST", "PATCH"}
                assert should_retry_status(method, status, keyed) == (
                    status == 429 or (safe and (status == 408 or status >= 500))
                )


@given(st.integers(0, 6), st.binary(max_size=128))
@example(0, b"[" * 2000)
def test_retry_budget_and_malformed_error(budget: int, suffix: bytes) -> None:
    api = MockAPI()
    for _ in range(budget + 1):
        api.add(
            httpx.Response(
                503,
                content=suffix + API_KEY.encode(),
                headers={"retry-after": "0", "x-request-id": API_KEY},
            )
        )
    with api.client(max_retries=budget) as client, pytest.raises(APIStatusError) as exc:
        client.sessions.retrieve_decision("s")
    assert exc.value.status == 503
    assert API_KEY not in str(exc.value)
    assert len(api.requests) == budget + 1


class FutureResponse(BaseModel):
    count: int


json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.text()
    | st.floats(allow_nan=False, allow_infinity=False),
    lambda child: st.lists(child) | st.dictionaries(st.text(), child),
    max_leaves=12,
)


@given(st.text().filter(lambda name: name != "count"), json_values)
@example("_fields_set", None)
@example("cls", [])
def test_unknown_fields_survive_strict_and_lenient_parsing(name: str, value: object) -> None:
    for fields in ({}, {"count": 1}):
        model = validate_response(FutureResponse, {**fields, name: value})
        assert model.model_extra == {name: value}
