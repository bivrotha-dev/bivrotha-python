"""Webhook verification and typed events (DX-41).

    from bivrotha.webhooks import construct_event

    event = construct_event(secret, raw_body, request.headers)
    if event["type"] == "key.rotate":
        ...

Every Bivrotha webhook is signed `x-bivrotha-signature: t=<unix>,v1=<hex hmac-sha256 of "<t>.<body>">`.
Verify against the raw body, before any JSON parsing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Mapping

from . import BivrothaError
from .webhooks_gen import SAMPLE_WEBHOOKS, WEBHOOK_SUCCESSORS, WEBHOOK_TYPES

__all__ = [
    "SAMPLE_WEBHOOKS",
    "WEBHOOK_SUCCESSORS",
    "WEBHOOK_TYPES",
    "construct_event",
    "sign_webhook",
    "verify_webhook",
]

SIGNATURE_HEADER = "x-bivrotha-signature"
EVENT_HEADER = "x-bivrotha-event"
DELIVERY_HEADER = "x-bivrotha-delivery"


def _text(body: str | bytes) -> str:
    return body if isinstance(body, str) else body.decode("utf-8")


def _hmac(secret: str, msg: str) -> str:
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


def sign_webhook(secret: str, body: str | bytes, t: int) -> str:
    """The signature header value for `body` at unix time `t`."""
    return f"t={t},v1={_hmac(secret, f'{t}.{_text(body)}')}"


def verify_webhook(secret: str, body: str | bytes, header: str | None, tolerance_sec: int = 300,
                   now: int | None = None) -> bool:
    """True when `header` signs `body` and its timestamp is within `tolerance_sec` of now.
    Any `v1` may match: while a secret is rotated the header carries one v1 per secret."""
    if not header:
        return False
    parts = [p.strip().split("=", 1) for p in header.split(",")]
    ts = next((p[1] for p in parts if len(p) == 2 and p[0] == "t"), "")
    v1s = [p[1] for p in parts if len(p) == 2 and p[0] == "v1" and p[1]]
    if not ts.lstrip("-").isdigit() or not v1s:
        return False
    if abs((int(time.time()) if now is None else now) - int(ts)) > tolerance_sec:
        return False
    want = _hmac(secret, f"{ts}.{_text(body)}")
    return any(hmac.compare_digest(v, want) for v in v1s)


def _error(status: int, code: str, message: str) -> BivrothaError:
    return BivrothaError(status, json.dumps({"error": code, "message": message}))


def _header(headers: Mapping[str, Any], name: str) -> str | None:
    for k, v in headers.items():
        if str(k).lower() == name:
            v = v[0] if isinstance(v, (list, tuple)) and v else v
            return v if isinstance(v, str) and v else None
    return None


def _type_of(data: Any) -> str | None:
    """The type of a body that carries no X-Bivrotha-Event (journey sends, or a bare signature)."""
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("type"), str):
        return data["type"]  # management envelope, incident
    if data.get("source") == "bivrotha" and data.get("status") in ("firing", "resolved"):
        return f"alert.{data['status']}"
    if data.get("name") == "journey.send":
        attrs = data.get("attributes")
        failed = isinstance(attrs, dict) and "reason" in attrs
        return "journey.message_failed" if failed else "journey.message_sent"
    if isinstance(data.get("kind"), str) and "change_id" in data:
        return data["kind"]  # profile change
    return None


def construct_event(secret: str, body: str | bytes, headers_or_signature: Mapping[str, Any] | str | None,
                    tolerance_sec: int = 300, now: int | None = None, event: str | None = None,
                    delivery_id: str | None = None, strict: bool = False) -> dict[str, Any]:
    """Verifies a webhook and returns {"type", "family", "delivery_id", "data"}.

    Pass the raw body and the request headers, or just the signature string with `event`.
    Raises BivrothaError with code webhook_signature_invalid (bad or missing signature, or a
    timestamp outside the tolerance) or webhook_payload_invalid (the body is not JSON). The legacy
    `sha256=<hmac of body>` of status subscriptions made before 2026-12-19 is accepted. The
    deprecated segment_entered / segment_exited arrive as audience_entered / audience_exited. A type
    this SDK version does not know is returned with family None, so a type added later never breaks
    a receiver; with strict=True it raises webhook_unknown_type instead."""
    raw = _text(body)
    headers = headers_or_signature if isinstance(headers_or_signature, Mapping) else None
    signature = (_header(headers, SIGNATURE_HEADER) if headers is not None else headers_or_signature) or ""
    if signature.startswith("sha256="):
        ok = hmac.compare_digest(signature[7:], _hmac(secret, raw))
    else:
        ok = verify_webhook(secret, raw, signature, tolerance_sec, now)
    if not ok:
        raise _error(401, "webhook_signature_invalid",
                     "webhook signature does not match the body, or its timestamp is outside the tolerance")
    try:
        data = json.loads(raw)
    except ValueError:
        raise _error(400, "webhook_payload_invalid", "webhook body is not JSON") from None
    named = (_header(headers, EVENT_HEADER) if headers is not None else None) or event or _type_of(data)
    kind = WEBHOOK_SUCCESSORS.get(named, named) if named else None
    family = WEBHOOK_TYPES.get(kind) if kind else None
    if not kind or (family is None and strict):
        raise _error(400, "webhook_unknown_type",
                     f"unknown webhook event type {kind}" if kind else "the webhook names no event type")
    delivery = (_header(headers, DELIVERY_HEADER) if headers is not None else None) or delivery_id
    if not delivery and family == "management" and isinstance(data, dict):
        delivery = data.get("id")
    return {"type": kind, "family": family, "delivery_id": delivery if isinstance(delivery, str) else None,
            "data": data}
