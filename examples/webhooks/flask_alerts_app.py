"""Didit team alert receiver for Flask (an Alert webhook destination).

pip install didit-sdk flask
DIDIT_ALERT_WEBHOOK_SECRET=whsec_... flask --app examples/webhooks/flask_alerts_app.py run --port 8000

Alerts are signed differently from verification webhooks, so they need their
own destination, secret and verifier: ``didit.webhooks.verify_alert``.

Safe by default: without a secret the route is not registered at all, bodies
above 64 KiB are refused with 413 before they are read, the list of handled
alert IDs is bounded, and any method other than POST gets 405 with an
``Allow`` header (Flask adds it for a POST-only route). Flask also answers
``OPTIONS`` itself with 200 and an ``Allow`` header, no body and no alert
handling; that is harmless and left as is.

The duplicate check is atomic inside one process (a lock). With several
workers or servers, keep the handled IDs in a shared database instead.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict

from flask import Flask, abort, request

import didit
from didit.webhooks import (
    BillingLowBalanceAlert,
    ServiceDegradedAlert,
    UnknownAlert,
    VerificationInReviewAlert,
)

MAX_BODY_BYTES = 64 * 1024  # alerts are a few hundred bytes
MAX_HANDLED_IDS = 10_000  # use your database in production

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES
# The full secret Didit showed when you added the destination, "whsec_" included.
SECRET = os.environ.get("DIDIT_ALERT_WEBHOOK_SECRET", "")
handled: OrderedDict[str, None] = OrderedDict()
_handled_lock = threading.Lock()


def _first_time(alert_id: str) -> bool:
    """Remember the most recent alert IDs; retries carry the same alert_id."""
    with _handled_lock:  # check, insert and eviction as one step
        if alert_id in handled:
            return False
        handled[alert_id] = None
        if len(handled) > MAX_HANDLED_IDS:
            handled.popitem(last=False)
        return True


def didit_alert() -> tuple[str, int]:
    try:
        alert = didit.webhooks.verify_alert(request.get_data(), request.headers, SECRET)
    except didit.WebhookVerificationError as err:
        abort(400, err.reason)  # answer 400, never 401/403/404/410

    if alert.alert_id and not _first_time(alert.alert_id):
        return "", 204

    value = alert.data.value if alert.data else None  # every field may be None
    if isinstance(alert, VerificationInReviewAlert):
        print("review needed:", value, alert.url)
    elif isinstance(alert, BillingLowBalanceAlert):
        print("top up the balance:", value)
    elif isinstance(alert, ServiceDegradedAlert) and alert.data:
        print("degraded:", alert.data.service, alert.data.status, alert.data.started_at)
    elif isinstance(alert, UnknownAlert):
        print("new alert type, ignored:", alert.webhook_type)
    else:
        print(alert.severity, alert.title)
    return "", 204


if SECRET:
    app.add_url_rule("/webhooks/didit-alerts", view_func=didit_alert, methods=["POST"])
else:
    app.logger.warning("DIDIT_ALERT_WEBHOOK_SECRET is not set: the alert route is not registered.")
