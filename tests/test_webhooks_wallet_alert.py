"""``wallet.alert.triggered``: a signed delivery verifies and parses into its type."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import pytest

from didit import webhooks
from didit.webhooks import WalletAlertTriggeredEvent

SECRET = "whsec_test_wallet_alert_0001"
NOW = 1_760_702_400
FIELDS: dict[str, Any] = {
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
}
ENVELOPE: dict[str, Any] = {
    "event_id": "dddddddd-0000-4000-8000-000000000001",
    "application_id": "eeeeeeee-0000-4000-8000-000000000001",
    "environment": "live",
    "timestamp": NOW,
    "created_at": NOW,
    "webhook_type": "wallet.alert.triggered",
}


def _receive(monkeypatch: pytest.MonkeyPatch, **changes: Any) -> WalletAlertTriggeredEvent:
    monkeypatch.setattr("didit.webhooks._verify.time.time", lambda: float(NOW))
    body = json.dumps({**FIELDS, **ENVELOPE, **changes}).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    event = webhooks.verify(body, {"X-Signature": signature, "X-Timestamp": str(NOW)}, SECRET)
    assert isinstance(event, WalletAlertTriggeredEvent)
    assert event.body_authenticated
    return event


def test_every_field_is_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    event = _receive(monkeypatch)
    for key, value in {**FIELDS, **ENVELOPE}.items():
        assert getattr(event, key) == value
    assert not event.model_extra


def test_null_fields_and_future_values_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    changes: dict[str, Any] = {
        "alert_event": "some_future_event",
        "alert_status": "SOME_FUTURE_STATUS",
        "alert_code": "SOME_FUTURE_CODE",
        "severity": "SOME_FUTURE_SEVERITY",
        "screening_source": "SOME_FUTURE_SOURCE",
        "triggered_at": None,
        "dominant_risk_category": None,
        "transaction_id": None,
    }
    event = _receive(monkeypatch, **changes)
    for key, value in changes.items():
        assert getattr(event, key) == value
