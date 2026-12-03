"""Bivrotha server SDK (stdlib only). Mirrors sdk/node: same routes, retries and envelope.

Consent is fail-closed: nothing is sent until `set_consent` is called, and only
events whose purpose is granted leave the process.
"""
from __future__ import annotations

import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

__all__ = ["Bivrotha", "BivrothaError", "normalize_contact"]

DEFAULT_PURPOSE = "analytics"


class BivrothaError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def normalize_contact(c: dict[str, str]) -> dict[str, str]:
    """Lowercase/trim email, E.164-ish phone. The edge tokenises; we never hash client-side."""
    out: dict[str, str] = {}
    if c.get("email"):
        out["email"] = c["email"].strip().lower()
    if c.get("phone"):
        digits = re.sub(r"[^\d+]", "", c["phone"])
        out["phone"] = "+" + digits[1:].replace("+", "") if digits.startswith("+") else digits
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _envelope(event_id: str, event: str, props: dict, subject: dict, purpose: str) -> dict:
    return {
        "event_id": event_id,
        "event": event,
        "timestamp": _now(),
        "subject": subject,
        "properties": props,
        "purpose": purpose,
    }


class Bivrotha:
    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        max_retries: int = 3,
        timeout: float = 10.0,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not api_key and not (client_id and client_secret):
            raise ValueError("api_key or client_id+client_secret required")
        self._base = base_url.rstrip("/")
        self._key, self._cid, self._secret = api_key, client_id, client_secret
        self._retries, self._timeout, self._sleep = max_retries, timeout, sleep
        self._open = opener or urllib.request.urlopen
        self._jwt: tuple[str, float] | None = None
        self._consent: frozenset[str] | None = None  # None = unset = denied

    def set_consent(self, purposes: Iterable[str]) -> None:
        self._consent = frozenset(purposes)

    def _allowed(self, purpose: str) -> bool:
        return self._consent is not None and purpose in self._consent

    def _request(self, req: urllib.request.Request) -> tuple[int, bytes]:
        try:
            with self._open(req, timeout=self._timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def token(self) -> str:
        if self._key:
            return self._key
        now = time.time()
        if self._jwt and self._jwt[1] - 30 > now:
            return self._jwt[0]
        body = urllib.parse.urlencode(
            {"grant_type": "client_credentials", "client_id": self._cid, "client_secret": self._secret}
        ).encode()
        req = urllib.request.Request(
            f"{self._base}/v1/oauth/token", data=body, method="POST",
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        status, raw = self._request(req)
        if status >= 300:
            raise BivrothaError(status, f"token request failed: {status}")
        j = json.loads(raw)
        self._jwt = (j["access_token"], now + j["expires_in"])
        return j["access_token"]

    def _send(self, method: str, path: str, body: Any = None, idem: str | None = None) -> Any:
        for attempt in range(self._retries + 1):
            last = attempt >= self._retries
            try:
                headers = {"authorization": f"Bearer {self.token()}"}
                data = None
                if body is not None:
                    headers["content-type"] = "application/json"
                    data = json.dumps(body).encode()
                if idem:
                    headers["idempotency-key"] = idem
                req = urllib.request.Request(self._base + path, data=data, method=method, headers=headers)
                status, raw = self._request(req)
            except (urllib.error.URLError, OSError):
                if last:
                    raise
                status, raw = 0, b""
            else:
                if status < 300:
                    return json.loads(raw) if raw and status != 204 else None
                if not (status == 429 or status >= 500) or last:
                    raise BivrothaError(status, raw.decode(errors="replace"))
            self._sleep(random.random() * min(5.0, 0.1 * 2**attempt))

    def track(self, event: str, props: dict | None = None, subject: dict | None = None,
              purpose: str = DEFAULT_PURPOSE) -> bool:
        """Returns False (and sends nothing) when the purpose is not consented. The key is reused across retries."""
        if not self._allowed(purpose):
            return False
        eid = str(uuid.uuid4())
        self._send("POST", "/v1/events", _envelope(eid, event, props or {}, subject or {}, purpose), eid)
        return True

    def batch(self, events: list[dict]) -> int:
        """Each item: event, props?, subject?, purpose?. Returns the number sent."""
        items = [
            _envelope(str(uuid.uuid4()), e["event"], e.get("props") or {}, e.get("subject") or {},
                      e.get("purpose") or DEFAULT_PURPOSE)
            for e in events
            if self._allowed(e.get("purpose") or DEFAULT_PURPOSE)
        ]
        if items:
            self._send("POST", "/v1/batch", {"events": items}, str(uuid.uuid4()))
        return len(items)

    def identify(self, account_id: str | None = None, anonymous_id: str | None = None,
                 contact: dict | None = None, traits: dict | None = None,
                 purpose: str = DEFAULT_PURPOSE) -> bool:
        if not self._allowed(purpose):
            return False
        subject = {k: v for k, v in (("accountId", account_id), ("anonymousId", anonymous_id)) if v}
        body: dict[str, Any] = {"subject": subject}
        if contact:
            body["contact"] = normalize_contact(contact)
        if traits:
            body["traits"] = traits
        self._send("POST", "/v1/identify", body, str(uuid.uuid4()))
        return True

    def features(self, subject: str, patterns: list[str], purpose: str) -> dict:
        q = urllib.parse.urlencode({"names": ",".join(patterns), "purpose": purpose}, safe=",*")
        return self._send("GET", f"/v1/profiles/{urllib.parse.quote(subject, safe='')}/features?{q}")

    def recommend(self, slot: str, catalog: str, subject: str | None = None,
                  limit: int | None = None, purpose: str | None = None) -> dict:
        req = {"slot": slot, "catalog": catalog}
        for k, v in (("subject", subject), ("limit", limit), ("purpose", purpose)):
            if v is not None:
                req[k] = v
        return self._send("POST", "/v1/recommend", req)
