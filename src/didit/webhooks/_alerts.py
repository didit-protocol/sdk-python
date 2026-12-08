"""Team alert webhooks: typed alerts and their verifier (docs/DESIGN.md section 9.5).

Alerts come from a separate Alert webhook destination and are signed
differently from verification webhooks: ``X-Signature-V2`` is the hex
HMAC-SHA256 of ``<X-Timestamp>.<raw body>``, keyed with the full ``whsec_``
secret, and the body carries no ``timestamp``. So :func:`verify_alert` is its
own entry point; :func:`didit.webhooks.verify` rejects every alert delivery.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal, Union, cast

from pydantic import Field

from .._exceptions import WebhookVerificationError
from .._models import BaseModel, validate_response
from ._canonical import parse_body
from ._verify import (
    _HEX,  # pyright: ignore[reportPrivateUsage]
    DEFAULT_TOLERANCE,
    HeadersLike,
    _check_tolerance,  # pyright: ignore[reportPrivateUsage]
    _matches,  # pyright: ignore[reportPrivateUsage]
    _secrets,  # pyright: ignore[reportPrivateUsage]
)

__all__ = [
    "AlertData",
    "AlertOrganization",
    "AlertWebhookEnvelope",
    "AlertWebhookPayload",
    "AmlMonitoringHitAlert",
    "BillingAutorefillFailedAlert",
    "BillingAutorefillFailedAlertData",
    "BillingBackupCardChargedAlert",
    "BillingBankConnectionsEndingAlert",
    "BillingLowBalanceAlert",
    "BusinessVerificationInReviewAlert",
    "ServiceDegradedAlert",
    "ServiceRecoveredAlert",
    "ServiceStatusAlertData",
    "TestAlert",
    "TransactionHeldAlert",
    "UnknownAlert",
    "VerificationInReviewAlert",
    "WebhookDeliveryFailingAlert",
    "parse_alert",
    "verify_alert",
]


class AlertOrganization(BaseModel):
    """The organization the alert is for. ``name`` may be empty."""

    id: str | None = None
    name: str | None = None


class AlertData(BaseModel):
    """What the alert is about. Keys a later alert adds stay readable
    (``model_extra``, or as attributes)."""

    event: str | None = None
    label: str | None = None
    value: str | None = None


class BillingAutorefillFailedAlertData(AlertData):
    """``data`` of ``alert.billing.autorefill_failed``."""

    paused: bool | None = None
    """``True`` when automatic top-ups are paused until the card is updated."""


class ServiceStatusAlertData(AlertData):
    """``data`` of ``alert.service.degraded`` and ``alert.service.recovered``."""

    service: str | None = None
    status: Literal["degraded", "down", "recovered"] | str | None = None
    incident_id: str | None = None
    service_name: str | None = None
    state: Literal["degraded", "down"] | str | None = None
    affected: str | None = None
    country_name: str | None = None
    started_at: str | None = None
    resolved_at: str | None = None
    duration_minutes: int | None = None
    title: str | None = None
    body: str | None = None


class AlertWebhookEnvelope(BaseModel):
    """Fields on every alert. Unknown fields are kept (``model_extra``).

    ``alert_id`` is the same on every retry of an alert: use it to skip duplicates.
    """

    webhook_type: str | None = None
    alert_id: str | None = None
    created_at: int | None = None
    severity: Literal["info", "warning", "critical"] | str | None = None
    organization: AlertOrganization | None = None
    title: str | None = None
    subtitle: str | None = None
    data: AlertData | None = None
    url: str | None = None


class VerificationInReviewAlert(AlertWebhookEnvelope):
    """``alert.verification.in_review``: a verification session needs manual review."""

    webhook_type: Literal["alert.verification.in_review"] = "alert.verification.in_review"  # pyright: ignore[reportIncompatibleVariableOverride]


class BusinessVerificationInReviewAlert(AlertWebhookEnvelope):
    """``alert.business_verification.in_review``: a business session needs manual review."""

    webhook_type: Literal["alert.business_verification.in_review"] = (  # pyright: ignore[reportIncompatibleVariableOverride]
        "alert.business_verification.in_review"
    )


class TransactionHeldAlert(AlertWebhookEnvelope):
    """``alert.transaction.held``: a transaction is held for review."""

    webhook_type: Literal["alert.transaction.held"] = "alert.transaction.held"  # pyright: ignore[reportIncompatibleVariableOverride]


class AmlMonitoringHitAlert(AlertWebhookEnvelope):
    """``alert.aml.monitoring_hit``: ongoing AML monitoring found a new hit."""

    webhook_type: Literal["alert.aml.monitoring_hit"] = "alert.aml.monitoring_hit"  # pyright: ignore[reportIncompatibleVariableOverride]


class BillingLowBalanceAlert(AlertWebhookEnvelope):
    """``alert.billing.low_balance``: the balance fell below its threshold."""

    webhook_type: Literal["alert.billing.low_balance"] = "alert.billing.low_balance"  # pyright: ignore[reportIncompatibleVariableOverride]


class BillingBankConnectionsEndingAlert(AlertWebhookEnvelope):
    """``alert.billing.bank_connections_ending``: bank connections end for lack of balance."""

    webhook_type: Literal["alert.billing.bank_connections_ending"] = (  # pyright: ignore[reportIncompatibleVariableOverride]
        "alert.billing.bank_connections_ending"
    )


class BillingAutorefillFailedAlert(AlertWebhookEnvelope):
    """``alert.billing.autorefill_failed``: an automatic top-up failed."""

    webhook_type: Literal["alert.billing.autorefill_failed"] = "alert.billing.autorefill_failed"  # pyright: ignore[reportIncompatibleVariableOverride]
    data: BillingAutorefillFailedAlertData | None = None  # pyright: ignore[reportIncompatibleVariableOverride]


class BillingBackupCardChargedAlert(AlertWebhookEnvelope):
    """``alert.billing.backup_card_charged``: the backup card paid a top-up."""

    webhook_type: Literal["alert.billing.backup_card_charged"] = (  # pyright: ignore[reportIncompatibleVariableOverride]
        "alert.billing.backup_card_charged"
    )


class WebhookDeliveryFailingAlert(AlertWebhookEnvelope):
    """``alert.webhook.delivery_failing``: deliveries to a webhook endpoint keep failing."""

    webhook_type: Literal["alert.webhook.delivery_failing"] = "alert.webhook.delivery_failing"  # pyright: ignore[reportIncompatibleVariableOverride]


class ServiceDegradedAlert(AlertWebhookEnvelope):
    """``alert.service.degraded``: a Didit service is degraded or down."""

    webhook_type: Literal["alert.service.degraded"] = "alert.service.degraded"  # pyright: ignore[reportIncompatibleVariableOverride]
    data: ServiceStatusAlertData | None = None  # pyright: ignore[reportIncompatibleVariableOverride]


class ServiceRecoveredAlert(AlertWebhookEnvelope):
    """``alert.service.recovered``: a degraded Didit service is back to normal."""

    webhook_type: Literal["alert.service.recovered"] = "alert.service.recovered"  # pyright: ignore[reportIncompatibleVariableOverride]
    data: ServiceStatusAlertData | None = None  # pyright: ignore[reportIncompatibleVariableOverride]


class TestAlert(AlertWebhookEnvelope):
    """``alert.test``: a team member sent a test from Team notifications."""

    __test__ = False  # not a pytest test class

    webhook_type: Literal["alert.test"] = "alert.test"  # pyright: ignore[reportIncompatibleVariableOverride]


class UnknownAlert(AlertWebhookEnvelope):
    """An alert type this version of the SDK does not know. ``payload`` holds
    the whole body."""

    payload: dict[str, Any] = Field(default_factory=dict)


AlertWebhookPayload = Union[
    VerificationInReviewAlert,
    BusinessVerificationInReviewAlert,
    TransactionHeldAlert,
    AmlMonitoringHitAlert,
    BillingLowBalanceAlert,
    BillingBankConnectionsEndingAlert,
    BillingAutorefillFailedAlert,
    BillingBackupCardChargedAlert,
    WebhookDeliveryFailingAlert,
    ServiceDegradedAlert,
    ServiceRecoveredAlert,
    TestAlert,
    UnknownAlert,
]
"""Every alert; narrow it with ``isinstance`` or ``match``."""

_ALERT_BY_TYPE: dict[str, type[AlertWebhookEnvelope]] = {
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


def parse_alert(payload: dict[str, Any]) -> AlertWebhookPayload:
    """Turn an alert body into its typed alert, never raising on unknown data.

    It does not check the signature: call :func:`verify_alert` on a delivery.
    """
    kind = payload.get("webhook_type")
    cls = _ALERT_BY_TYPE.get(kind) if isinstance(kind, str) else None
    if cls is None:
        envelope = {k: payload[k] for k in AlertWebhookEnvelope.model_fields if k in payload}
        return validate_response(UnknownAlert, {**envelope, "payload": payload})  # type: ignore[no-any-return]
    return validate_response(cls, payload)  # type: ignore[no-any-return]


_ALERT_DIGITS = re.compile(r"^[0-9]+\Z")
_MAX_TIMESTAMP_DIGITS = 20  # longer is centuries away from now: out of tolerance
_MALFORMED = object()  # a header sent more than once, or not text


def _alert_headers(headers: HeadersLike) -> dict[str, object]:
    """``X-Timestamp`` and ``X-Signature-V2`` exactly as received: never
    trimmed, and ``_MALFORMED`` when one is repeated or is not a string."""
    wanted = ("x-timestamp", "x-signature-v2")
    pairs: Iterable[tuple[Any, Any]]
    pairs = cast("Mapping[Any, Any]", headers).items() if isinstance(headers, Mapping) else headers
    out: dict[str, object] = {}
    for raw_name, raw_value in pairs:
        if isinstance(raw_name, bytes):  # raw ASGI scope["headers"]
            raw_name = raw_name.decode("latin-1")
        name = str(raw_name).lower()
        if name.startswith("http_"):  # WSGI environ / Django request.META
            name = name[5:].replace("_", "-")
        if name not in wanted:
            continue
        value: object = raw_value
        if isinstance(value, (list, tuple)):
            items = cast("Sequence[Any]", value)
            value = items[0] if len(items) == 1 else _MALFORMED
        if isinstance(value, bytes):
            value = value.decode("latin-1")
        if not isinstance(value, str):
            value = _MALFORMED
        out[name] = _MALFORMED if name in out else value
    return out


def verify_alert(
    raw_body: bytes | bytearray | memoryview | str,
    headers: HeadersLike,
    secret: str | Sequence[str] | None,
    *,
    tolerance: int = DEFAULT_TOLERANCE,
) -> AlertWebhookPayload:
    """Verify a team alert delivery and return its typed alert.

    Pass the exact bytes of the request body and the full signing secret of
    the Alert webhook destination, ``whsec_`` prefix included (or a list of
    secrets while you switch to a rotated one). The checks run in this order,
    and the body is parsed only after all of them pass:

    1. ``X-Timestamp`` is unix seconds (ASCII digits only) within ``tolerance``
       seconds of now;
    2. ``X-Signature-V2`` is 64 lowercase hex characters equal to the HMAC-SHA256
       of ``<X-Timestamp>.<raw body>``, compared in constant time;
    3. the body is a JSON object with a string ``webhook_type``.

    Both headers are checked as received, before the body is read: a value
    with surrounding whitespace, or a header sent twice, is rejected.

    Raises :class:`didit.WebhookVerificationError` (see ``reason``) for anything
    the request carries, or :class:`didit.ConfigurationError` for a missing or
    empty secret or a negative tolerance.
    """
    keys = _secrets(secret)
    _check_tolerance(tolerance)
    received = _alert_headers(headers)

    # 1-2. The timestamp, as received: ASCII digits only, then the replay window.
    header = received.get("x-timestamp")
    if not isinstance(header, str) or not _ALERT_DIGITS.match(header):
        raise WebhookVerificationError(
            "missing_timestamp", "The alert delivery has no X-Timestamp of unix seconds."
        )
    if len(header) > _MAX_TIMESTAMP_DIGITS or abs(time.time() - int(header)) > tolerance:
        raise WebhookVerificationError(
            "timestamp_out_of_tolerance",
            f"X-Timestamp is more than {tolerance} seconds away from now; it may be a replay.",
        )

    # 3. The signature, as received: present, then 64 lowercase hex characters,
    # before the body is touched.
    signature = received.get("x-signature-v2")
    if signature is None or signature == "":
        raise WebhookVerificationError(
            "missing_signature", "The alert delivery has no X-Signature-V2 header."
        )
    if not isinstance(signature, str) or not _HEX.match(signature):
        raise WebhookVerificationError(
            "invalid_signature", "X-Signature-V2 is not a lowercase hex HMAC-SHA256."
        )

    # 4. The HMAC over the exact body bytes, compared in constant time.
    try:
        raw = raw_body.encode("utf-8") if isinstance(raw_body, str) else bytes(raw_body)
    except UnicodeEncodeError as exc:  # a str with a lone surrogate was never signed
        raise WebhookVerificationError(
            "invalid_signature", "The alert body is not the text Didit signed."
        ) from exc
    if not _matches(header.encode("ascii") + b"." + raw, keys, [signature]):
        raise WebhookVerificationError(
            "invalid_signature", "The alert signature does not match the secret."
        )

    # 5. Only now parse the body.
    payload = parse_body(raw)
    if not isinstance(payload.get("webhook_type"), str):
        raise WebhookVerificationError(
            "invalid_payload", "The alert body has no string webhook_type."
        )
    return parse_alert(payload)
