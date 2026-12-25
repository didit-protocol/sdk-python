"""Formal cryptographic and protocol invariants (Hypothesis + exhaustive proofs)."""

from __future__ import annotations

import hmac
import json
import math
from unittest.mock import patch

import httpx
import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from didit import (
    APIResponseValidationError,
    APIStatusError,
    WebhookVerificationError,
    webhooks,
)
from didit._base_client import parse_retry_after, retry_delay, should_retry_status
from didit._models import BaseModel, validate_response
from didit._utils import MAX_JSON_DEPTH, decode_json_bytes
from didit.webhooks._verify import _matches
from tests.mock_api import API_KEY, MockAPI


@given(st.binary(), st.binary(min_size=1, max_size=100))
def test_binary_mac_constant_time_and_tamper_rejection(message: bytes, key: bytes) -> None:
    digest = hmac.digest(key, message, "sha256").hex()
    with patch("hmac.compare_digest", wraps=hmac.compare_digest) as compare:
        assert _matches(message, [key], [digest])
        compare.assert_called_once_with(digest, digest)
    if message:
        altered = bytes([message[0] ^ 1]) + message[1:]
        assert not _matches(altered, [key], [digest])
    altered_key = bytes([key[0] ^ 1]) + key[1:]
    assert not _matches(message, [altered_key], [digest])


def _flip_all_bits(value: bytes) -> list[bytes]:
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
        for altered in _flip_all_bits(body):
            with pytest.raises(WebhookVerificationError):
                webhooks.verify(altered, header, key.decode())
        for altered in _flip_all_bits(mac):
            with pytest.raises(WebhookVerificationError) as exc:
                webhooks.verify(body, {"X-Signature": altered.hex()}, key.decode())
            assert exc.value.reason == "invalid_signature"
        for altered in _flip_all_bits(key):
            assert not _matches(body, [altered], [mac.hex()])


@given(
    st.binary(min_size=1, max_size=256),
    st.binary(min_size=1, max_size=64),
    st.integers(min_value=0, max_value=2047),
)
def test_arbitrary_single_bit_tamper_rejected(message: bytes, key: bytes, bit_pos: int) -> None:
    mac = hmac.digest(key, message, "sha256")
    hex_mac = mac.hex()

    msg_bit = bit_pos % (len(message) * 8)
    bi, shift = divmod(msg_bit, 8)
    bad_msg = message[:bi] + bytes([message[bi] ^ (1 << shift)]) + message[bi + 1 :]
    assert not _matches(bad_msg, [key], [hex_mac])

    mac_bit = bit_pos % (len(mac) * 8)
    mi, mshift = divmod(mac_bit, 8)
    bad_mac = mac[:mi] + bytes([mac[mi] ^ (1 << mshift)]) + mac[mi + 1 :]
    assert not _matches(message, [key], [bad_mac.hex()])

    key_bit = bit_pos % (len(key) * 8)
    ki, kshift = divmod(key_bit, 8)
    bad_key = key[:ki] + bytes([key[ki] ^ (1 << kshift)]) + key[ki + 1 :]
    assert not _matches(message, [bad_key], [hex_mac])


@given(st.text(), st.integers(0, 10**6), st.integers(-1_000_000, 2_000_000_000))
@example("", 0, 1_760_702_400)
@example("José \U0001f600", 300, -100)
def test_unicode_delivery_buffers_and_replay_edges(text: str, tolerance: int, ts: int) -> None:
    body = json.dumps({"extra": text, "score": 87.0, "timestamp": ts}, ensure_ascii=False).encode()
    canonical = webhooks.canonical_json(json.loads(body)).encode("utf-8", "surrogatepass")
    for name, message in (("X-Signature", body), ("X-Signature-V2", canonical)):
        header = {name: hmac.digest(b"k", message, "sha256").hex()}
        if ts >= 0:
            header["X-Timestamp"] = str(ts)
        for sign in (-1, 1):
            with patch("didit.webhooks._verify.time.time", return_value=ts + sign * tolerance):
                assert webhooks.verify(body, header, "k", tolerance=tolerance).body_authenticated
            with (
                patch("didit.webhooks._verify.time.time", return_value=ts + sign * (tolerance + 1)),
                pytest.raises(WebhookVerificationError) as exc,
            ):
                webhooks.verify(body, header, "k", tolerance=tolerance)
            assert exc.value.reason == "timestamp_out_of_tolerance"
    # Verify all accepted raw_body buffer types round-trip identically.
    raw_header = {"X-Signature": hmac.digest(b"k", body, "sha256").hex()}
    with patch("didit.webhooks._verify.time.time", return_value=ts):
        for buf in (bytearray(body), memoryview(body), body.decode("utf-8")):
            assert webhooks.verify(buf, raw_header, "k", tolerance=tolerance).body_authenticated


@given(st.text())
@example("")
@example("-1")
@example("1.0")
@example("9" * 21)
@example("0" * 20 + "1")
@example("1 ")
@example("1\r")
@example(" 1")
@example("01")
@example("0001")
def test_malformed_timestamp_headers(value: str) -> None:
    # A stripped 1-to-20-digit ASCII decimal equal to 1 matches timestamp=1 and
    # proceeds to signature verification; every other value fails timestamp check.
    stripped = value.strip()
    matches_one = (
        len(stripped) <= 20 and stripped.isascii() and stripped.isdigit() and int(stripped) == 1
    )
    with (
        patch("didit.webhooks._verify.time.time", return_value=1),
        pytest.raises(WebhookVerificationError) as exc,
    ):
        webhooks.verify(b'{"timestamp":1}', {"X-Timestamp": value, "X-Signature": "0" * 64}, "k")
    assert exc.value.reason == ("invalid_signature" if matches_one else "timestamp_mismatch")


@given(st.text(min_size=1, max_size=128))
def test_malformed_signature_headers_rejected(candidate: str) -> None:
    body = b'{"timestamp":1}'
    valid = hmac.digest(b"k", body, "sha256").hex()
    if candidate.strip() == valid:
        return
    with (
        patch("didit.webhooks._verify.time.time", return_value=1),
        pytest.raises(WebhookVerificationError) as exc,
    ):
        webhooks.verify(body, {"X-Signature": candidate}, "k")
    assert exc.value.reason in ("invalid_signature", "missing_signature")


@given(st.integers(min_value=-10, max_value=10**9))
@example(0)
@example(1024)
def test_backoff_monotonicity_and_ceiling(attempt: int) -> None:
    idx = min(max(attempt, 0), 4)
    ceiling = (0.5, 1.0, 2.0, 4.0, 8.0)[idx]
    delay = retry_delay(attempt, None)
    assert math.isfinite(delay)
    assert 0.0 <= delay <= ceiling
    with patch("didit._base_client.random.uniform", side_effect=lambda low, high: high):
        assert retry_delay(attempt, None) == ceiling
        next_ceiling = retry_delay(attempt + 1, None)
        assert ceiling <= next_ceiling <= 8.0


@given(st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=64))
@example("inf")
@example("-inf")
@example("nan")
@example("1e500")
@example("Mon, 01 Jan 0001 00:00:00 GMT")
@example("Fri, 31 Dec 9999 23:59:59 GMT")
def test_retry_after_bounds_and_safety(header_value: str) -> None:
    parsed = parse_retry_after(httpx.Headers({"Retry-After": header_value}))
    if parsed is not None:
        assert math.isfinite(parsed)
        assert 0.0 <= parsed <= 60.0


def test_retry_status_matrix() -> None:
    for method in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS", "POST", "PATCH"):
        for keyed in (False, True):
            for status in range(400, 600):
                safe = keyed or method not in {"POST", "PATCH"}
                assert should_retry_status(method, status, keyed) == (
                    status == 429 or (safe and (status == 408 or status >= 500))
                )


@settings(deadline=None)
@given(
    st.integers(min_value=400, max_value=499).filter(lambda s: s not in (408, 429)),
    st.integers(min_value=1, max_value=4),
)
def test_non_retryable_client_errors_never_retry(status: int, max_retries: int) -> None:
    api = MockAPI().add(httpx.Response(status, json={"detail": "client error"}))
    with api.client(max_retries=max_retries) as client, pytest.raises(APIStatusError) as exc:
        client.sessions.retrieve_decision("s")
    assert exc.value.status == status
    assert len(api.requests) == 1


@settings(deadline=None)
@given(st.integers(0, 6), st.binary(max_size=128))
@example(0, b"[" * 2000)
@example(0, b'{"detail": "' + API_KEY.encode())
def test_retry_budget_and_malformed_error_redaction(budget: int, suffix: bytes) -> None:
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
    assert API_KEY not in repr(exc.value)
    assert API_KEY not in exc.value.message
    assert exc.value.request_id == "[redacted]"
    assert exc.value.response.request.headers["x-api-key"] == "[redacted]"
    assert len(api.requests) == budget + 1


def test_deeply_nested_success_bodies_raise_typed_validation_error() -> None:
    for deep in (
        b"[" * 30_000 + b"]" * 30_000,
        b'{"a":' * 30_000 + b"1" + b"}" * 30_000,
    ):
        api = MockAPI().add(httpx.Response(200, content=deep))
        with api.client(max_retries=0) as client, pytest.raises(APIResponseValidationError) as exc:
            client.sessions.retrieve_decision("s")
        assert exc.value.response.request.headers["x-api-key"] == "[redacted]"

        api_page = MockAPI().add(httpx.Response(200, content=deep))
        with (
            api_page.client(max_retries=0) as client,
            pytest.raises(APIResponseValidationError) as exc2,
        ):
            client.businesses.list()
        assert exc2.value.response.request.headers["x-api-key"] == "[redacted]"


def test_json_nesting_depth_boundaries() -> None:
    # Exact boundary: MAX_JSON_DEPTH succeeds, MAX_JSON_DEPTH + 1 raises ValueError.
    assert isinstance(decode_json_bytes(b"[" * MAX_JSON_DEPTH + b"]" * MAX_JSON_DEPTH), list)
    with pytest.raises(ValueError, match="nesting depth"):
        decode_json_bytes(b"[" * (MAX_JSON_DEPTH + 1) + b"]" * (MAX_JSON_DEPTH + 1))

    deep_obj_ok = b'{"a":' * MAX_JSON_DEPTH + b"1" + b"}" * MAX_JSON_DEPTH
    deep_obj_bad = b'{"a":' * (MAX_JSON_DEPTH + 1) + b"1" + b"}" * (MAX_JSON_DEPTH + 1)
    assert isinstance(decode_json_bytes(deep_obj_ok), dict)
    with pytest.raises(ValueError, match="nesting depth"):
        decode_json_bytes(deep_obj_bad)

    # Wide-but-shallow payloads and brackets inside strings (with escapes) are never rejected.
    wide = json.dumps([{"i": i} for i in range(MAX_JSON_DEPTH + 50)]).encode()
    assert len(decode_json_bytes(wide)) == MAX_JSON_DEPTH + 50

    tricky_string = json.dumps(
        {"text": "[" * (MAX_JSON_DEPTH + 50) + '\\"\\\\' + "{" * (MAX_JSON_DEPTH + 50)}
    ).encode()
    assert isinstance(decode_json_bytes(tricky_string), dict)

    # UTF-8 BOM and UTF-16 respect the same depth boundary.
    bom_wide = b"\xef\xbb\xbf" + wide
    assert len(decode_json_bytes(bom_wide)) == MAX_JSON_DEPTH + 50
    utf16_bad = ("[" * (MAX_JSON_DEPTH + 1) + "]" * (MAX_JSON_DEPTH + 1)).encode("utf-16")
    with pytest.raises(ValueError, match="nesting depth"):
        decode_json_bytes(utf16_bad)

    # Leading closing brackets never let depth underflow to bypass the limit.
    underflow = b"]" * 500 + b"[" * (MAX_JSON_DEPTH + 1) + b"]" * (MAX_JSON_DEPTH + 1)
    with pytest.raises(ValueError, match="nesting depth"):
        decode_json_bytes(underflow)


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
@example("self", {"a": 1})
@example("__dict__", True)
@example("model_extra", "x")
def test_unknown_fields_survive_strict_and_lenient_parsing(name: str, value: object) -> None:
    for fields in ({}, {"count": 1}):
        model = validate_response(FutureResponse, {**fields, name: value})
        assert model.model_extra == {name: value}
