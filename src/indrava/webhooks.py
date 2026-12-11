"""Verify a webhook delivery (Standard Webhooks: docs "Receive webhooks")."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from typing import cast

from .events import WebhookEvent


class WebhookVerificationError(Exception):
    pass


def verify_webhook(secret: str, body: bytes | str, headers: Mapping[str, str], *, tolerance: int = 300, now: float | None = None) -> WebhookEvent:
    """Returns the parsed event, or raises `WebhookVerificationError`. `body` is the raw request body."""
    lower = {k.lower(): v for k, v in headers.items()}
    msg_id, timestamp, given = (lower.get(f"webhook-{n}") for n in ("id", "timestamp", "signature"))
    if not (msg_id and timestamp and given):
        raise WebhookVerificationError("Missing webhook headers")
    try:
        age = abs((time.time() if now is None else now) - int(timestamp))
    except ValueError:
        raise WebhookVerificationError("Bad timestamp") from None
    if age > tolerance:
        raise WebhookVerificationError("Timestamp outside the tolerance")
    raw = body.encode() if isinstance(body, str) else body
    key = base64.b64decode(secret.removeprefix("whsec_"))
    expected = hmac.new(key, f"{msg_id}.{timestamp}.".encode() + raw, hashlib.sha256).digest()
    for part in given.split(" "):  # several are listed while a secret is rotated
        version, _, value = part.partition(",")
        if version == "v1" and value:
            try:
                if hmac.compare_digest(base64.b64decode(value), expected):
                    return cast(WebhookEvent, json.loads(raw))
            except ValueError:
                continue
    raise WebhookVerificationError("No signature matches")
