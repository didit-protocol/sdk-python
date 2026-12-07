"""Didit team alert receiver for Flask (an Alert webhook destination).

pip install didit-sdk flask
DIDIT_ALERT_WEBHOOK_SECRET=whsec_... flask --app examples/webhooks/flask_alerts_app.py run --port 8000

Alerts are signed differently from verification webhooks, so they need their
own destination, secret and verifier: ``didit.webhooks.verify_alert``.
"""

from __future__ import annotations

import os

from flask import Flask, abort, request

import didit
from didit.webhooks import (
    BillingLowBalanceAlert,
    ServiceDegradedAlert,
    UnknownAlert,
    VerificationInReviewAlert,
)

app = Flask(__name__)
# The full secret Didit showed when you added the destination, "whsec_" included.
SECRET = os.environ["DIDIT_ALERT_WEBHOOK_SECRET"]
handled: set[str] = set()  # use your database in production


@app.post("/webhooks/didit-alerts")
def didit_alert() -> tuple[str, int]:
    try:
        alert = didit.webhooks.verify_alert(request.get_data(), request.headers, SECRET)
    except didit.WebhookVerificationError as err:
        abort(400, err.reason)  # answer 400, never 401/403/404/410

    if alert.alert_id in handled:  # retries carry the same alert_id
        return "", 204
    if alert.alert_id:
        handled.add(alert.alert_id)

    if isinstance(alert, VerificationInReviewAlert):
        print("review needed:", alert.data.value if alert.data else None, alert.url)
    elif isinstance(alert, BillingLowBalanceAlert):
        print("top up the balance:", alert.data.value if alert.data else None)
    elif isinstance(alert, ServiceDegradedAlert) and alert.data:
        print("degraded:", alert.data.service, alert.data.status, alert.data.started_at)
    elif isinstance(alert, UnknownAlert):
        print("new alert type, ignored:", alert.webhook_type)
    else:
        print(alert.severity, alert.title)
    return "", 204
