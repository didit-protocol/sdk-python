"""Team alert webhooks (DESIGN 9.5): the alert verifier and the typed alerts.

The deliveries are the 12 request examples the contract publishes
(``tests/fixtures/alert-examples.json``, copied from openapi-25.json), signed
here the way the alert sender signs them: hex HMAC-SHA256 of
``<X-Timestamp>.<raw body>`` keyed with the full ``whsec_`` secret.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import pathlib
from typing import Any

import pytest

from didit import AsyncDidit, ConfigurationError, Didit, WebhookVerificationError, webhooks
from didit.webhooks import (
    AlertData,
    AmlMonitoringHitAlert,
    BillingAutorefillFailedAlert,
    BillingAutorefillFailedAlertData,
    BillingBackupCardChargedAlert,
    BillingBankConnectionsEndingAlert,
    BillingLowBalanceAlert,
    BusinessVerificationInReviewAlert,
    ServiceDegradedAlert,
    ServiceRecoveredAlert,
    ServiceStatusAlertData,
    TestAlert,
    TransactionHeldAlert,
    UnknownAlert,
    VerificationInReviewAlert,
    WebhookDeliveryFailingAlert,
    canonical_json,
)
from didit.webhooks._alerts import _ALERT_BY_TYPE  # pyright: ignore[reportPrivateUsage]

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "alert-examples.json").read_text("utf-8"))
EXAMPLES: dict[str, dict[str, Any]] = FIXTURE["examples"]
SECRET = "whsec_test_alert_0123456789abcdef"
NOW = 1_795_594_600

EXPECTED: dict[str, type[webhooks.AlertWebhookEnvelope]] = {
    "alert.verification.in_review": VerificationInReviewAlert,
    "alert.business_verification.in_review": BusinessVerificationInReviewAlert,
    "alert.transaction.held": TransactionHeldAlert,
    "alert.aml.monitoring_hit": AmlMonitoringHitAlert,
    "alert.billing.low_balance": BillingLowBalanceAlert,
    "alert.billing.bank_connections_ending": BillingBankConnectionsEndingAlert,
    "alert.billing.autorefill_failed": BillingAutorefillFailedAlert,
    "alert.billing.backup_card_charged": BillingBackupCardChargedAlert,
    "alert.webhook.delivery_failing": WebhookDeliveryFailingAlert,
    "alert.service.degraded": ServiceDegradedAlert,
    "alert.service.recovered": ServiceRecoveredAlert,
    "alert.test": TestAlert,
}


@pytest.fixture(autouse=True)
def frozen_time(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [float(NOW)]
    monkeypatch.setattr("didit.webhooks._alerts.time.time", lambda: now[0])
    return now


def _sign(timestamp: str, body: bytes, secret: str = SECRET) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def _delivery(
    payload: dict[str, Any], timestamp: int = NOW, secret: str = SECRET
) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload, separators=(",", ":")).encode()
    return body, {
        "Content-Type": "application/json",
        "X-Timestamp": str(timestamp),
        "X-Signature-V2": _sign(str(timestamp), body, secret),
    }


def _reason(body: bytes | str, headers: Any, secret: Any = SECRET, **kwargs: Any) -> str:
    with pytest.raises(WebhookVerificationError) as info:
        webhooks.verify_alert(body, headers, secret, **kwargs)
    return info.value.reason


# --- published examples --------------------------------------------------------


def test_the_fixture_covers_every_typed_alert() -> None:
    assert set(EXAMPLES) == set(_ALERT_BY_TYPE) == set(EXPECTED)


@pytest.mark.parametrize("webhook_type", sorted(EXPECTED))
def test_every_published_example_verifies_into_its_type(webhook_type: str) -> None:
    payload = EXAMPLES[webhook_type]
    body, headers = _delivery(payload)

    alert = webhooks.verify_alert(body, headers, SECRET)

    assert type(alert) is EXPECTED[webhook_type]
    assert alert.webhook_type == webhook_type
    assert alert.alert_id == payload["alert_id"]
    assert alert.created_at == payload["created_at"]
    assert alert.severity == payload["severity"]
    assert alert.organization is not None
    assert alert.organization.id == payload["organization"]["id"]
    assert alert.title == payload["title"]
    assert alert.subtitle == payload["subtitle"]
    assert alert.url == payload["url"]
    assert isinstance(alert.data, AlertData)
    assert alert.data.event == payload["data"]["event"]
    assert alert.data.label == payload["data"]["label"]
    assert alert.data.value == payload["data"]["value"]
    assert alert.to_dict() == payload


def test_known_answer_vector() -> None:
    """Computed independently with ``openssl dgst -sha256 -hmac``, so the signed
    string itself is pinned, not only this file's own signing helper."""
    body = b'{"alert_id":"alt_000000000000000c","webhook_type":"alert.test"}'
    headers = {
        "X-Timestamp": "1795594511",
        "X-Signature-V2": "eabd9c5f20bfde457bbdc509e0785a42e3719c6940d78b2d77fb9e248344a338",
    }
    alert = webhooks.verify_alert(body, headers, SECRET, tolerance=100)
    assert isinstance(alert, TestAlert)


def test_autorefill_failed_types_paused() -> None:
    body, headers = _delivery(EXAMPLES["alert.billing.autorefill_failed"])
    alert = webhooks.verify_alert(body, headers, SECRET)
    assert isinstance(alert, BillingAutorefillFailedAlert)
    assert isinstance(alert.data, BillingAutorefillFailedAlertData)
    assert alert.data.paused is True


def test_service_alerts_type_their_incident() -> None:
    body, headers = _delivery(EXAMPLES["alert.service.degraded"])
    degraded = webhooks.verify_alert(body, headers, SECRET)
    assert isinstance(degraded, ServiceDegradedAlert)
    assert isinstance(degraded.data, ServiceStatusAlertData)
    assert degraded.data.service == "service_aml_screening"
    assert degraded.data.status == "degraded"
    assert degraded.data.resolved_at is None
    assert degraded.data.duration_minutes is None

    body, headers = _delivery(EXAMPLES["alert.service.recovered"])
    recovered = webhooks.verify_alert(body, headers, SECRET)
    assert isinstance(recovered, ServiceRecoveredAlert)
    assert isinstance(recovered.data, ServiceStatusAlertData)
    assert recovered.data.status == "recovered"
    assert recovered.data.incident_id == degraded.data.incident_id
    assert recovered.data.resolved_at == "2026-11-25T08:15:00+00:00"
    assert recovered.data.duration_minutes == 15


def test_raw_bytes_are_signed_not_a_re_serialisation() -> None:
    """Pretty-printed, non-ASCII bytes verify as sent; the verifier never re-encodes them."""
    payload = {**EXAMPLES["alert.test"], "organization": {"id": "x", "name": "Café — Ünïcode"}}
    body = json.dumps(payload, indent=4, ensure_ascii=False).encode("utf-8")
    headers = {"X-Timestamp": str(NOW), "X-Signature-V2": _sign(str(NOW), body)}
    alert = webhooks.verify_alert(body, headers, SECRET)
    assert alert.organization is not None
    assert alert.organization.name == "Café — Ünïcode"
    assert (
        webhooks.verify_alert(body.decode("utf-8"), headers, SECRET).alert_id == payload["alert_id"]
    )
    assert webhooks.verify_alert(memoryview(body), headers, SECRET).alert_id == payload["alert_id"]


# --- forward compatibility -----------------------------------------------------


def test_unknown_alert_type_keeps_the_whole_body() -> None:
    payload = {
        **EXAMPLES["alert.test"],
        "webhook_type": "alert.future.thing",
        "severity": "emergency",
        "new_top_level": {"nested": [1, 2]},
    }
    body, headers = _delivery(payload)

    alert = webhooks.verify_alert(body, headers, SECRET)

    assert isinstance(alert, UnknownAlert)
    assert alert.webhook_type == "alert.future.thing"
    assert alert.alert_id == payload["alert_id"]
    assert alert.severity == "emergency"
    assert alert.payload == payload


def test_unknown_data_and_envelope_keys_stay_readable() -> None:
    payload = json.loads(json.dumps(EXAMPLES["alert.billing.low_balance"]))
    payload["data"]["threshold"] = "$20.00"
    payload["region"] = "eu"
    body, headers = _delivery(payload)

    alert = webhooks.verify_alert(body, headers, SECRET)

    assert isinstance(alert, BillingLowBalanceAlert)
    assert alert.data is not None
    assert alert.data.model_extra == {"threshold": "$20.00"}
    assert alert.model_extra == {"region": "eu"}
    assert alert.to_dict() == payload


def test_a_body_that_does_not_match_the_schema_still_parses() -> None:
    payload = {**EXAMPLES["alert.test"], "data": "not an object", "created_at": "yesterday"}
    body, headers = _delivery(payload)
    alert = webhooks.verify_alert(body, headers, SECRET)
    assert isinstance(alert, TestAlert)
    assert alert.alert_id == payload["alert_id"]


@pytest.mark.parametrize("webhook_type", [None, 7, ["alert.test"]])
def test_a_signed_body_without_a_string_webhook_type_is_invalid_payload(
    webhook_type: Any,
) -> None:
    payload = {k: v for k, v in EXAMPLES["alert.test"].items() if k != "webhook_type"}
    if webhook_type is not None:
        payload["webhook_type"] = webhook_type
    body, headers = _delivery(payload)
    assert _reason(body, headers) == "invalid_payload"


def test_parse_alert_keeps_a_body_without_webhook_type_as_unknown() -> None:
    payload = {k: v for k, v in EXAMPLES["alert.test"].items() if k != "webhook_type"}
    alert = webhooks.parse_alert(payload)
    assert isinstance(alert, UnknownAlert)
    assert alert.payload == payload


# --- signature -----------------------------------------------------------------


def test_changed_bytes_are_rejected() -> None:
    body, headers = _delivery(EXAMPLES["alert.billing.low_balance"])
    tampered = body.replace(b"$12.00", b"$99.00")
    assert tampered != body
    assert _reason(tampered, headers) == "invalid_signature"
    assert _reason(body + b" ", headers) == "invalid_signature"
    assert _reason(body[:-1], headers) == "invalid_signature"


def test_re_serialised_json_is_rejected() -> None:
    """The signature covers the exact bytes: a parsed and re-encoded body fails."""
    body, headers = _delivery(EXAMPLES["alert.test"])
    reencoded = json.dumps(json.loads(body), indent=2).encode()
    assert _reason(reencoded, headers) == "invalid_signature"


def test_the_timestamp_is_part_of_the_signed_string() -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    assert _reason(body, {**headers, "X-Timestamp": str(NOW - 1)}) == "invalid_signature"


@pytest.mark.parametrize(
    "secret",
    [
        "whsec_test_alert_0123456789abcdee",  # another secret
        "test_alert_0123456789abcdef",  # the secret without its whsec_ prefix
    ],
)
def test_a_wrong_secret_is_rejected(secret: str) -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    assert _reason(body, headers, secret) == "invalid_signature"


def test_a_signature_made_without_the_prefix_is_rejected() -> None:
    """A sender keyed with the bare secret is not Didit: the key is the full secret."""
    body, headers = _delivery(EXAMPLES["alert.test"], secret="test_alert_0123456789abcdef")
    assert _reason(body, headers) == "invalid_signature"


@pytest.mark.parametrize(
    "mangle",
    [
        str.upper,
        lambda s: s[:-1],
        lambda s: s + "0",
        lambda s: s[:-1] + ("0" if s[-1] != "0" else "1"),
        lambda s: "sha256=" + s,
        lambda s: "g" * 64,
        lambda s: " " + s,
        lambda s: s + " ",
        lambda s: s + "\n",
        lambda s: "\t" + s,
    ],
)
def test_malformed_or_wrong_signatures_are_rejected(mangle: Any) -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    headers["X-Signature-V2"] = mangle(headers["X-Signature-V2"])
    assert _reason(body, headers) == "invalid_signature"


def test_a_missing_signature_is_rejected() -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    del headers["X-Signature-V2"]
    assert _reason(body, headers) == "missing_signature"
    # The raw-body X-Signature of verification webhooks does not count for alerts.
    headers["X-Signature"] = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert _reason(body, headers) == "missing_signature"
    assert _reason(body, {**headers, "X-Signature-V2": ""}) == "missing_signature"


def test_a_rotation_list_accepts_any_listed_secret() -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    assert isinstance(webhooks.verify_alert(body, headers, ["whsec_old", SECRET]), TestAlert)
    assert _reason(body, headers, ["whsec_old", "whsec_older"]) == "invalid_signature"


def test_header_names_are_case_insensitive_and_pairs_work() -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    lower = {k.lower(): v for k, v in headers.items()}
    assert isinstance(webhooks.verify_alert(body, lower, SECRET), TestAlert)
    assert isinstance(webhooks.verify_alert(body, list(headers.items()), SECRET), TestAlert)
    asgi: Any = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    assert isinstance(webhooks.verify_alert(body, asgi, SECRET), TestAlert)
    wsgi = {"HTTP_" + k.upper().replace("-", "_"): v for k, v in headers.items()}
    assert isinstance(webhooks.verify_alert(body, wsgi, SECRET), TestAlert)


# --- timestamp -----------------------------------------------------------------


@pytest.mark.parametrize("offset", [-301, 301, -86_400, 10**9])
def test_stale_or_future_timestamps_are_rejected(offset: int) -> None:
    body, headers = _delivery(EXAMPLES["alert.test"], timestamp=NOW + offset)
    assert _reason(body, headers) == "timestamp_out_of_tolerance"


@pytest.mark.parametrize("offset", [-300, 0, 300])
def test_timestamps_within_five_minutes_are_accepted(offset: int) -> None:
    body, headers = _delivery(EXAMPLES["alert.test"], timestamp=NOW + offset)
    assert isinstance(webhooks.verify_alert(body, headers, SECRET), TestAlert)


def test_tolerance_is_configurable() -> None:
    body, headers = _delivery(EXAMPLES["alert.test"], timestamp=NOW - 60)
    assert _reason(body, headers, tolerance=59) == "timestamp_out_of_tolerance"
    assert isinstance(webhooks.verify_alert(body, headers, SECRET, tolerance=60), TestAlert)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "abc",
        "-1",
        "+1795594600",
        "1795594600.0",
        " ",
        " 1795594600",
        "1795594600 ",
        "1795594600\n",
        "\u0661\u0667\u0669\u0665",
    ],
)
def test_a_missing_or_malformed_timestamp_is_rejected(value: str | None) -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    if value is None:
        del headers["X-Timestamp"]
    else:
        headers["X-Timestamp"] = value
    assert _reason(body, headers) == "missing_timestamp"


@pytest.mark.parametrize("value", ["1" * 21, "9" * 5000, "0" * 30 + str(NOW)])
def test_a_very_long_timestamp_is_out_of_tolerance_without_converting(value: str) -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    headers["X-Timestamp"] = value
    assert _reason(body, headers) == "timestamp_out_of_tolerance"


@pytest.mark.parametrize("name", ["X-Timestamp", "X-Signature-V2"])
def test_a_repeated_header_is_rejected(name: str) -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    pairs = [*headers.items(), (name, headers[name])]
    expected = "missing_timestamp" if name == "X-Timestamp" else "invalid_signature"
    assert _reason(body, pairs) == expected
    assert _reason(body, {**headers, name: [headers[name], headers[name]]}) == expected
    # One value in a list (multi-value header APIs) is still accepted.
    assert isinstance(
        webhooks.verify_alert(body, {**headers, name: [headers[name]]}, SECRET), TestAlert
    )


def test_a_header_that_is_not_text_is_rejected() -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    assert _reason(body, {**headers, "X-Timestamp": NOW}) == "missing_timestamp"
    assert _reason(body, {**headers, "X-Signature-V2": 5}) == "invalid_signature"


def test_a_malformed_signature_is_rejected_before_the_body_is_read() -> None:
    class Untouchable(bytes):
        def __bytes__(self) -> bytes:
            raise AssertionError("the body was read")

    headers = {"X-Timestamp": str(NOW), "X-Signature-V2": "nothex"}
    assert _reason(Untouchable(b"{}"), headers) == "invalid_signature"


def test_the_checks_run_in_the_documented_order() -> None:
    body = b"{not json"
    stale = str(NOW - 3600)
    assert _reason(body, {"X-Signature-V2": "x"}) == "missing_timestamp"
    assert _reason(body, {"X-Timestamp": stale}) == "timestamp_out_of_tolerance"
    assert _reason(body, {"X-Timestamp": str(NOW)}) == "missing_signature"
    assert _reason(body, {"X-Timestamp": str(NOW), "X-Signature-V2": "x"}) == "invalid_signature"
    good = {"X-Timestamp": str(NOW), "X-Signature-V2": _sign(str(NOW), body)}
    assert _reason(body, good) == "invalid_payload"


def test_the_timestamp_is_checked_before_the_signature() -> None:
    body, headers = _delivery(EXAMPLES["alert.test"], timestamp=NOW - 3600)
    headers["X-Signature-V2"] = "0" * 64
    assert _reason(body, headers) == "timestamp_out_of_tolerance"


# --- parsing happens last ------------------------------------------------------


@pytest.mark.parametrize("body", [b"{not json", b"[1,2]", b'"text"', b"\xff\xfe", b'{"a":NaN}'])
def test_a_signed_body_that_is_not_a_json_object_is_invalid_payload(body: bytes) -> None:
    headers = {"X-Timestamp": str(NOW), "X-Signature-V2": _sign(str(NOW), body)}
    assert _reason(body, headers) == "invalid_payload"


def test_an_unsigned_body_is_rejected_before_it_is_parsed() -> None:
    headers = {"X-Timestamp": str(NOW), "X-Signature-V2": "0" * 64}
    assert _reason(b"{not json", headers) == "invalid_signature"


def test_a_str_body_with_a_lone_surrogate_is_invalid_signature() -> None:
    headers = {"X-Timestamp": str(NOW), "X-Signature-V2": "0" * 64}
    assert _reason('{"a":"\ud800"}', headers) == "invalid_signature"
    assert _reason('{"a":"\ud800"}', {"X-Timestamp": str(NOW)}) == "missing_signature"


# --- configuration -------------------------------------------------------------


@pytest.mark.parametrize("secret", [None, "", [], ["whsec_a", ""], b"whsec_bytes", [b"x"], 5])
def test_a_missing_or_bad_secret_is_a_configuration_error(secret: Any) -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    with pytest.raises(ConfigurationError):
        webhooks.verify_alert(body, headers, secret)


@pytest.mark.parametrize("tolerance", [-1, float("nan"), True, "300"])
def test_a_bad_tolerance_is_a_configuration_error(tolerance: Any) -> None:
    body, headers = _delivery(EXAMPLES["alert.test"])
    with pytest.raises(ConfigurationError):
        webhooks.verify_alert(body, headers, SECRET, tolerance=tolerance)


# --- independence from verification webhooks ----------------------------------


def test_verify_rejects_an_alert_delivery() -> None:
    """The verification verifier needs a body timestamp, which alerts never carry."""
    body, headers = _delivery(EXAMPLES["alert.test"])
    with pytest.raises(WebhookVerificationError) as info:
        webhooks.verify(body, headers, SECRET)
    assert info.value.reason == "missing_timestamp"


def test_verify_alert_rejects_a_verification_delivery() -> None:
    payload = {"webhook_type": "status.updated", "timestamp": NOW, "session_id": "s-1"}
    body = json.dumps(payload).encode()
    headers = {
        "X-Timestamp": str(NOW),
        "X-Signature": hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest(),
        "X-Signature-V2": hmac.new(
            SECRET.encode(), canonical_json(payload).encode(), hashlib.sha256
        ).hexdigest(),
    }
    assert _reason(body, headers) == "invalid_signature"


def test_parse_alert_never_checks_a_signature() -> None:
    alert = webhooks.parse_alert(dict(EXAMPLES["alert.transaction.held"]))
    assert isinstance(alert, TransactionHeldAlert)


def test_client_webhooks_verify_alert_delegates() -> None:
    body, headers = _delivery(EXAMPLES["alert.aml.monitoring_hit"])
    assert isinstance(
        Didit(api_key=None).webhooks.verify_alert(body, headers, SECRET), AmlMonitoringHitAlert
    )
    assert isinstance(
        AsyncDidit(api_key=None).webhooks.verify_alert(body, headers, SECRET), AmlMonitoringHitAlert
    )


# --- contract ------------------------------------------------------------------


def test_the_typed_alerts_match_the_synced_contract() -> None:
    """Once the spec sync brings the alert contract into ``openapi/``, the typed
    alerts and the fixture must agree with it (DESIGN 9.5)."""
    spec = json.loads((ROOT / "openapi" / "verification.json").read_text("utf-8"))
    alert_type = spec["components"]["schemas"].get("AlertWebhookType")
    if alert_type is None:
        pytest.skip("openapi/verification.json does not carry the alert contract yet")
    assert set(alert_type["enum"]) == set(_ALERT_BY_TYPE)
    for name in alert_type["enum"]:
        operation = spec["x-webhooks"][name]["post"]
        example = operation["requestBody"]["content"]["application/json"]["example"]
        assert example == EXAMPLES[name], name
