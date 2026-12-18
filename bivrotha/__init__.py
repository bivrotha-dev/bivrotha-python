"""Bivrotha server SDK (stdlib only). Mirrors sdk/node: same routes, retries and envelope.

Consent is fail-closed: nothing is sent until `set_consent` is called, and only
events whose purpose is granted leave the process.
"""
from __future__ import annotations

import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from .envelope_gen import PURPOSES, Envelope, Subject
from .flags import evaluate as evaluate_flag

__all__ = ["Bivrotha", "BivrothaError", "evaluate_flag", "money", "normalize_contact"]

DEFAULT_PURPOSE = "analytics"


class BivrothaError(Exception):
    """Parses the API error shape {error, message, fields:[{path, rule}], requestId, docs}.
    `body` is kept raw; non-JSON bodies become the message."""

    def __init__(self, status: int, body: str):
        try:
            j = json.loads(body) if body else {}
        except ValueError:
            j = {}
        j = j if isinstance(j, dict) else {}
        self.status = status
        self.body = body
        self.code = str(j.get("error") or j.get("code") or f"http_{status}")
        self.message = str(j.get("message") or body[:500] or self.code)
        self.fields = [f for f in j.get("fields") or [] if isinstance(f, dict) and "path" in f]
        self.request_id = j.get("requestId")
        self.docs = j.get("docs")
        super().__init__(f"bivrotha: http {status} {self.code}: {self.message}")

    @property
    def retryable(self) -> bool:
        return self.status in (0, 408, 429) or self.status >= 500


def normalize_contact(c: dict[str, str]) -> dict[str, str]:
    """Lowercase/trim email, E.164-ish phone. The edge tokenises; we never hash client-side."""
    out: dict[str, str] = {}
    if c.get("email"):
        out["email"] = c["email"].strip().lower()
    if c.get("phone"):
        digits = re.sub(r"[^\d+]", "", c["phone"])
        out["phone"] = "+" + digits[1:].replace("+", "") if digits.startswith("+") else digits
    return out


_ZERO = set("BIF CLP DJF GNF JPY KMF KRW MGA PYG RWF UGX VND VUV XAF XOF XPF".split())
_THREE = set("BHD JOD KWD OMR TND".split())
_DECIMAL = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")


def money(amount: float | int | str, currency: str) -> dict[str, str]:
    """The money type (EV-12) for `revenue` and prices: {"amount": "<decimal>", "currency": "ISO"}.

    A number is rounded to the currency's minor unit; a string must already be a decimal. Negative
    amounts are refunds. Raises ValueError on a bad amount or currency.
    ``client.track("purchase", {"order_id": "o1", "revenue": money(12.3, "eur")})``
    """
    c = currency.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", c):
        raise ValueError(f"money: {currency!r} is not an ISO 4217 code")
    if isinstance(amount, bool):
        raise ValueError("money: a bool is not an amount")
    if isinstance(amount, (int, float)):
        digits = 0 if c in _ZERO else 3 if c in _THREE else 2
        if amount != amount or amount in (float("inf"), float("-inf")):
            raise ValueError(f"money: {amount!r} is not a decimal amount")
        a = f"{amount:.{digits}f}"
    else:
        a = amount.strip()
    if not _DECIMAL.match(a):
        raise ValueError(f"money: {amount!r} is not a decimal amount")
    return {"amount": a, "currency": c}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _uuid7() -> str:
    """The edge requires UUIDv7 event ids (stdlib only has v7 from 3.14)."""
    b = bytearray(int(time.time() * 1000).to_bytes(6, "big") + os.urandom(10))
    b[6] = b[6] & 0x0F | 0x70
    b[8] = b[8] & 0x3F | 0x80
    return str(uuid.UUID(bytes=bytes(b)))


def _envelope(event_id: str, event: str, props: dict, subject: dict, purpose: str,
              identifiers: list | None = None) -> Envelope:
    """Proto-JSON event.v1.Envelope. The scoped id falls back to account/anonymous id, then a fresh one."""
    scoped = subject.get("propertyIdScoped") or subject.get("anonymousId") or subject.get("accountId") or event_id
    wire: Subject = {"propertyIdScoped": scoped}
    if subject.get("accountId"):
        wire["accountId"] = subject["accountId"]
    if identifiers:
        wire["identifiers"] = identifiers
    return {
        "eventId": event_id,
        "eventName": event,
        "schemaVersion": 1,
        "occurredAt": _now(),
        "subject": wire,
        "purposes": [PURPOSES.get(purpose, purpose)],
        "attributes": props,
        "provenance": {"sdk": "bivrotha-py", "sdkVersion": "0.1.0"},
    }


class Bivrotha:
    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        property_id: str | None = None,
        max_retries: int = 3,
        timeout: float = 10.0,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        flags_ttl: float = 30.0,
        environment: str | None = None,
    ):
        if not api_key and not (client_id and client_secret):
            raise ValueError("api_key or client_id+client_secret required")
        self._base = base_url.rstrip("/")
        self._key, self._cid, self._secret = api_key, client_id, client_secret
        self._property = property_id  # set: api_key is a property secret sent as X-Bivrotha-* headers
        self._retries, self._timeout, self._sleep = max_retries, timeout, sleep
        self._open = opener or urllib.request.urlopen
        self._jwt: tuple[str, float] | None = None
        self._consent: frozenset[str] | None = None  # None = unset = denied
        # Flags ruleset v2, fetched once and re-read every flags_ttl seconds (evaluated in-process).
        self._flags_ttl, self._env_override = flags_ttl, environment
        self._flags: tuple[dict[str, dict], str | None, float] | None = None
        self._exposed: dict[str, None] = {}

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
                headers = (
                    {"x-bivrotha-property": self._property, "x-bivrotha-secret": self._key}
                    if self._property
                    else {"authorization": f"Bearer {self.token()}"}
                )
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
        eid = _uuid7()
        self._send("POST", "/v1/events", _envelope(eid, event, props or {}, subject or {}, purpose), eid)
        return True

    def batch(self, events: list[dict]) -> int:
        """Each item: event, props?, subject?, purpose?. Returns the number sent."""
        items = [
            _envelope(_uuid7(), e["event"], e.get("props") or {}, e.get("subject") or {},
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
        ids = [{"kind": k, "value": v} for k, v in normalize_contact(contact or {}).items()]
        eid = _uuid7()
        self._send("POST", "/v1/identify", _envelope(eid, "identify", traits or {}, subject, purpose, ids), eid)
        return True

    def features(self, subject: str, patterns: list[str], purpose: str) -> dict:
        q = urllib.parse.urlencode({"names": ",".join(patterns), "purpose": purpose}, safe=",*")
        return self._send("GET", f"/v1/profiles/{urllib.parse.quote(subject, safe='')}/features?{q}")

    def recommend(self, slot: str | None = None, catalog: str | None = None, subject: str | None = None,
                  limit: int | None = None, purpose: str | None = None, **body) -> dict:
        """The one recommend body (docs/recommendations.md). Extra keyword arguments are sent as-is:
        strategy, itemId, segmentId, candidateIds, seenIds, filters, rules, fields."""
        req = {k: v for k, v in body.items() if v is not None}
        for k, v in (("slot", slot), ("catalog", catalog), ("subject", subject), ("limit", limit), ("purpose", purpose)):
            if v is not None:
                req[k] = v
        return self._send("POST", "/v1/recommend", req)

    # Flags (FLG-1..6): local evaluation of ruleset v2, same results as the engine and sdk/node.

    def refresh_flags(self) -> dict[str, dict]:
        """Fetches the property's flag document now."""
        doc = self._send("GET", "/v1/flags") or {}
        flags = {f["key"]: f for f in doc.get("flags") or []}
        self._flags = (flags, doc.get("environment"), time.monotonic())
        return flags

    def _ruleset(self) -> tuple[dict[str, dict], str | None]:
        # shortcut: lazy TTL re-read, no SSE stream; add /v1/flags/stream if seconds matter.
        if self._flags is None or time.monotonic() - self._flags[2] >= self._flags_ttl:
            try:
                self.refresh_flags()
            except (BivrothaError, OSError, ValueError):
                if self._flags is None:
                    raise
        assert self._flags is not None
        return self._flags[0], self._flags[1]

    def flag_decision(self, key: str, subject: str | None, *, segments: list[str] | None = None,
                      traits: dict | None = None, fallback: str = "control") -> dict:
        """{variant, value, exposure, reason}. `subject` should be the account id once known, so the
        variant is the same on every device (FLG-3). Without the personalization purpose, or for an
        unknown flag, the fallback. One `$exposure` event is logged per subject, flag and variant."""
        miss = {"variant": fallback, "value": fallback, "exposure": False}
        if not self._allowed("personalization"):
            return {**miss, "reason": "no_consent"}
        try:
            flags, env = self._ruleset()
        except (BivrothaError, OSError, ValueError):
            return {**miss, "reason": "unknown_flag"}
        f = flags.get(key)
        if f is None:
            return {**miss, "reason": "unknown_flag"}
        d = evaluate_flag(f, {
            "subject": subject, "personalization": True, "segments": segments or [],
            "traits": traits or {}, "environment": self._env_override or env,
            "now": int(time.time() * 1000),
        })
        if d["exposure"] and subject:
            self._expose(key, d["variant"], subject)
        return {**d, "reason": "evaluated" if d["exposure"] else "default"}

    def _expose(self, key: str, variant: str, subject: str) -> None:
        k = f"{key}\0{variant}\0{subject}"
        if k in self._exposed or not self._allowed(DEFAULT_PURPOSE):
            return
        self._exposed[k] = None
        if len(self._exposed) > 50_000:  # bounded: forget the oldest; readouts dedupe repeats
            del self._exposed[next(iter(self._exposed))]
        try:
            self.track("$exposure", {"flag": key, "variant": variant}, {"anonymousId": subject})
        except (BivrothaError, OSError):
            pass  # an exposure must never break the caller's request

    def flag(self, key: str, subject: str | None, **kw: Any) -> str:
        return self.flag_decision(key, subject, **kw)["variant"]

    def flag_value(self, key: str, subject: str | None, fallback: Any, **kw: Any) -> Any:
        """Typed value (FLG-5): `fallback` without consent, for an unknown flag or another type."""
        d = self.flag_decision(key, subject, **kw)
        v = d["value"] if d["reason"] in ("evaluated", "default") else None
        if v is None or fallback is None:
            return fallback if v is None else v
        if isinstance(fallback, bool) or isinstance(v, bool):
            return v if isinstance(v, bool) and isinstance(fallback, bool) else fallback
        if isinstance(fallback, (int, float)):
            return v if isinstance(v, (int, float)) else fallback
        return v if isinstance(v, type(fallback)) else fallback
