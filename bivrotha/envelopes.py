"""Sending signed envelopes to a connector source (IN-41).

    from bivrotha.envelopes import send_envelopes

    results = send_envelopes(ingest_url, secret, [{"id": "e1", "type": "acme.form.submitted",
                                                   "occurred_at": "2026-12-19T10:00:00Z",
                                                   "person": {"id": "acc_1"}}])

`ingest_url` is the `ingestUrl` of `POST /integrations`; the body is signed with the source's secret
like a webhook (`x-bivrotha-signature`).
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping, Sequence

from . import BivrothaError
from .webhooks import SIGNATURE_HEADER, sign_webhook

__all__ = ["MAX_ENVELOPE_BATCH", "send_envelopes"]

# At most this many envelopes in one request (the edge answers 400 too_many past it).
MAX_ENVELOPE_BATCH = 100

Post = Callable[[str, Mapping[str, str], bytes], "tuple[int, str]"]


def _urllib_post(url: str, headers: Mapping[str, str], body: bytes) -> "tuple[int, str]":
    req = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def send_envelopes(ingest_url: str, secret: str, envelopes: Sequence[Mapping[str, Any]], *,
                   post: Post | None = None, now: int | None = None) -> "list[dict[str, Any]]":
    """Sends 1 to MAX_ENVELOPE_BATCH envelopes in one request, signed with `secret`. A batch is not
    atomic: read the per-item results, one per envelope in request order. A single envelope that the
    consent lane did not keep comes back with `lane: "anonymous"`. Raises BivrothaError for a refused
    request (401, 400 too_many); an empty or oversized batch is refused without a request."""
    if not envelopes or len(envelopes) > MAX_ENVELOPE_BATCH:
        raise BivrothaError(400, json.dumps({
            "error": "too_many",
            "message": f"a batch holds 1 to {MAX_ENVELOPE_BATCH} envelopes, got {len(envelopes)}",
        }))
    body = json.dumps(envelopes[0] if len(envelopes) == 1 else list(envelopes), separators=(",", ":"))
    t = int(time.time()) if now is None else now
    status, text = (post or _urllib_post)(
        ingest_url,
        {"content-type": "application/json", SIGNATURE_HEADER: sign_webhook(secret, body, t)},
        body.encode(),
    )
    try:
        answer = json.loads(text) if text else {}
    except ValueError:
        answer = {}
    answer = answer if isinstance(answer, dict) else {}
    if not 200 <= status < 300:
        raise BivrothaError(status, text if answer else json.dumps({"message": f"HTTP {status}"}))
    if isinstance(answer.get("results"), list):
        return answer["results"]
    first = envelopes[0]
    out: dict[str, Any] = {"id": first["id"], "status": "accepted", "events": int(answer.get("accepted") or 0)}
    warnings = answer.get("warnings")
    if isinstance(warnings, list) and warnings and isinstance(warnings[0], dict):
        out["lane"] = "anonymous"
        out["reason"] = warnings[0].get("code")
    return [out]
