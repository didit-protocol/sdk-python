"""``wallet.alert.triggered``: a signed delivery parsed into its typed event (DESIGN 9.4)."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import pytest

from didit import WebhookVerificationError, webhooks
from didit.webhooks import UnknownEvent, WalletAlertTriggeredEvent, canonical_json

SECRET = "whsec_test_wallet_alert_0001"
NOW = 1_760_702_400

# The fields service-didit-verification builds in crypto_monitoring_webhooks.py,
# plus the standard envelope. Synthetic ids and address.
BODY: dict[str, Any] = {
    "alert_id": "aaaaaaaa-0000-4000-8000-000000000001",
    "alert_event": "opened",
    "alert_status": "OPEN",
    "alert_code": "SANCTIONS_EXPOSURE",
    "alert_title": "Sanctions exposure",
    "risk_score": 92,
    "severity": "CRITICAL",
    "sanctions_hit": True,
    "triggered_at": "2026-12-03T09:00:00.123456+00:00",
    "screened_address_id": "bbbbbbbb-0000-4000-8000-000000000001",
    "wallet_address": "0x1111111111111111111111111111111111111111",
    "blockchain": "BASE",
    "dominant_risk_category": "sanctions",
    "ongoing_monitoring": True,
    "screening_source": "TRANSACTION",
    "transaction_id": "cccccccc-0000-4000-8000-000000000001",
    "event_id": "dddddddd-0000-4000-8000-000000000001",
    "application_id": "eeeeeeee-0000-4000-8000-000000000001",
    "environment": "live",
    "timestamp": NOW,
    "created_at": NOW,
    "webhook_type": "wallet.alert.triggered",
}


@pytest.fixture(autouse=True)
def frozen_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("didit.webhooks._verify.time.time", lambda: float(NOW))


def _sign(message: bytes) -> str:
    return hmac.new(SECRET.encode(), message, hashlib.sha256).hexdigest()


def _delivery(payload: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
    """A delivery signed the way service-didit-verification signs one."""
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    headers = {
        "X-Signature": _sign(body),
        "X-Signature-V2": _sign(canonical_json(payload).encode()),
        "X-Timestamp": str(NOW),
    }
    return body, headers


def _receive(**changes: Any) -> WalletAlertTriggeredEvent:
    body, headers = _delivery({**BODY, **changes})
    event = webhooks.verify(body, headers, SECRET)
    assert isinstance(event, WalletAlertTriggeredEvent)
    return event


def test_parses_every_field_of_a_signed_delivery() -> None:
    event = _receive()
    assert event.model_dump() == BODY
    assert event.model_extra == {}
    assert event.verified_by == "signature"
    assert event.body_authenticated is True


def test_keeps_null_fields_and_values_this_version_does_not_know() -> None:
    changed = {
        "alert_event": "some_future_event",
        "alert_status": "SOME_FUTURE_STATUS",
        "alert_code": "SOME_FUTURE_CODE",
        "severity": "SOME_FUTURE_SEVERITY",
        "screening_source": "SOME_FUTURE_SOURCE",
        "triggered_at": None,
        "dominant_risk_category": None,
        "transaction_id": None,
    }
    event = _receive(**changed, new_field={"a": 1})
    assert event.model_dump() == {**BODY, **changed, "new_field": {"a": 1}}
    assert event.model_extra == {"new_field": {"a": 1}}


def test_rejects_a_changed_body() -> None:
    body, headers = _delivery(BODY)
    tampered = body.replace(b'"risk_score":92', b'"risk_score":1')
    assert tampered != body
    with pytest.raises(WebhookVerificationError) as info:
        webhooks.verify(tampered, headers, SECRET)
    assert info.value.reason == "invalid_signature"


def test_a_malformed_body_never_raises_and_keeps_values_as_sent() -> None:
    event = webhooks.parse_event(
        {**BODY, "risk_score": "high", "sanctions_hit": {"x": 1}, "alert_id": ["x"]}
    )
    assert isinstance(event, WalletAlertTriggeredEvent)
    loose: Any = event
    assert loose.risk_score == "high"
    assert loose.sanctions_hit == {"x": 1}
    assert loose.alert_id == ["x"]
    assert event.wallet_address == BODY["wallet_address"]


def test_a_similar_unknown_type_stays_unknown() -> None:
    payload = {**BODY, "webhook_type": "wallet.alert.cleared"}
    body, headers = _delivery(payload)
    event = webhooks.verify(body, headers, SECRET)
    assert isinstance(event, UnknownEvent)
    assert event.payload == payload
