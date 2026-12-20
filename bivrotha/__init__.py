"""Bivrotha server SDK (stdlib only). Mirrors sdk/node: same routes, retries and envelope.

Consent is fail-closed: nothing is sent until `set_consent` is called, and only
events whose purpose is granted leave the process.
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import copy
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Iterable, Iterator, TypedDict

from . import routes_gen as routes
from .admin_gen import AdminMixin
from ._admin import _q

SDK_VERSION = "0.4.2"
from .envelope_gen import PURPOSES, Envelope, Subject
from .flags import evaluate as evaluate_flag

__all__ = ["Aspects", "Bivrotha", "BivrothaError", "InvalidCursor", "Jobs", "RecommendFilters", "SizeEntry", "BatchResult", "PlanUpgradeRequired", "QuotaExceeded", "event_id_from", "evaluate_flag", "money", "normalize_contact", "read_sse", "units", "valid_traceparent"]

DEFAULT_PURPOSE = "analytics"
# Client credentials are exchanged at the management app, not the edge (C7).
DEFAULT_TOKEN_URL = "https://app.bivrotha.com/api/oauth/token"
DEFAULT_EDGE_URL = "https://edge.bivrotha.com"


def env_default(name: str) -> str | None:
    """The variables the CLI, the MCP server and every server SDK share (CLI-1): BIVROTHA_<name>
    wins; NET_<name> is the deprecated pre-rename spelling. Empty counts as unset."""
    legacy = os.environ.get("NET_API_TOKEN") if name == "TOKEN" else None
    return os.environ.get(f"BIVROTHA_{name}") or os.environ.get(f"NET_{name}") or legacy or None


class SizeEntry(TypedDict, total=False):
    """One entry of the `sizes` preference (PF-72): a size in one garment domain. At most 100 entries,
    none twice. `domain` (shoes or footwear, tops, bottoms, dresses, outerwear) and `value` (the size as
    written in its system, 1 to 32 characters) are required; `system` (us, uk, eu, fr, it, jp, au, intl,
    alpha, cm, in, mondopoint; without one the catalog's or org's system is assumed), `scale` (mens,
    womens, kids, unisex), `width` and `length` (kept, not compared) are optional."""

    domain: str
    value: str
    system: str
    scale: str
    width: str
    length: str


class RecommendFilters(TypedDict, total=False):
    """The `filters` of a recommend request (docs/recommendations.md, "Every filter, and how it matches").
    A value of `attributes` / `excludeAttributes` is a scalar (equal), a list (any of, at most 100) or a
    range {"gte", "gt", "lte", "lt"}. A category also covers the ones below it."""

    channels: list[str]  # MK-72: items listed (an available offer, with inStock) on one of these; each then has "offer"
    priceMin: float
    priceMax: float
    currency: str
    categories: list[str]
    brands: list[str]
    owners: list[str]
    locale: str
    attributes: dict[str, Any]
    excludeAttributes: dict[str, Any]
    excludeOwners: list[str]
    excludeBrands: list[str]
    excludeCategories: list[str]
    createdSince: str
    hasImage: bool
    inStock: bool
    excludeSeen: bool
    excludePurchased: bool
    excludeIds: list[str]
    knownOnly: bool


class BivrothaError(Exception):
    """Parses the API error shape {error, message, fields:[{path, rule}], requestId, docs, retryable,
    retryAfter}. `body` is kept raw; non-JSON bodies become the message. `retryable` is the body's own
    answer; `retry_after` is the seconds to wait: the Retry-After header, else the body's retryAfter (None when neither)."""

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
        self._body_retryable = j["retryable"] if isinstance(j.get("retryable"), bool) else None
        wait = j.get("retryAfter")
        self.retry_after = wait if isinstance(wait, (int, float)) and not isinstance(wait, bool) and wait > 0 else None
        super().__init__(f"bivrotha: http {status} {self.code}: {self.message}")

    @property
    def retryable(self) -> bool:
        """The body's `retryable` when the server sent it, else true for 0, 408, 429 and 5xx.
        Never 429 erase_rate_limited: the hourly erase budget does not refill by retrying."""
        if self.code in ("erase_rate_limited", "quota_exceeded"):
            return False
        if self._body_retryable is not None:
            return self._body_retryable
        return self.status in (0, 408, 429) or self.status >= 500


class PlanUpgradeRequired(BivrothaError):
    """402 plan_upgrade_required: the org's plan lacks `feature`; `required_plan` includes it."""

    def __init__(self, status: int, body: str):
        super().__init__(status, body)
        j = json.loads(body)
        self.required_plan = j.get("requiredPlan")
        self.feature = j.get("feature")


class QuotaExceeded(BivrothaError):
    """429 quota_exceeded (OP-45): the plan's quota on `meter` is used up until `resets_at`. Never retried;
    `retry_after` is the seconds to the reset, for the caller to decide."""

    def __init__(self, status: int, body: str):
        super().__init__(status, body)
        try:
            j = json.loads(body)
        except ValueError:
            j = {}
        j = j if isinstance(j, dict) else {}
        num = lambda v: v if isinstance(v, int) and not isinstance(v, bool) else None
        s = lambda v: v if isinstance(v, str) else None
        self.meter = s(j.get("meter"))
        self.scope = s(j.get("scope"))
        self.limit = num(j.get("limit"))
        self.used = num(j.get("used"))
        self.resets_at = s(j.get("resetsAt"))
        self.upgrade_url = s(j.get("upgradeUrl"))


class InvalidCursor(BivrothaError):
    """400 whose fields carry rule invalid_cursor: pass nextCursor back unchanged, with the same sort."""

    def __init__(self, status: int, body: str):
        super().__init__(status, body)
        self.code = "invalid_cursor"


def _http_error(status: int, body: str, retry_after: str | None = None) -> BivrothaError:
    """The one place an HTTP failure becomes an exception; 403 keeps its code (server_only, forbidden)."""
    e = BivrothaError(status, body)
    if e.code == "plan_upgrade_required":
        return PlanUpgradeRequired(status, body)
    if status == 429 and e.code == "quota_exceeded":
        e = QuotaExceeded(status, body)
    elif status == 400 and any(f.get("rule") == "invalid_cursor" for f in e.fields):
        return InvalidCursor(status, body)
    if retry_after and retry_after.strip().isdigit():
        e.retry_after = int(retry_after)
    return e


def normalize_contact(c: dict[str, str]) -> dict[str, str]:
    """Lowercase/trim email, E.164-ish phone. The edge tokenises; we never hash client-side."""
    out: dict[str, str] = {}
    if c.get("email"):
        out["email"] = c["email"].strip().lower()
    if c.get("phone"):
        digits = re.sub(r"[^\d+]", "", c["phone"])
        out["phone"] = "+" + digits[1:].replace("+", "") if digits.startswith("+") else digits
    return out


def read_sse(lines: Iterable[bytes]):
    """Yields {event, id, data} for each server-sent event in a byte-line stream."""
    ev: dict[str, str] = {"event": "message", "id": ""}
    data: list[str] | None = None
    for raw in lines:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data is not None:
                yield {**ev, "data": "\n".join(data)}
            ev, data = {"event": "message", "id": ""}, None
        elif not line.startswith(":"):
            k, _, v = line.partition(":")
            v = v[1:] if v.startswith(" ") else v
            if k in ("event", "id"):
                ev[k] = v
            elif k == "data":
                data = (data or []) + [v]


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


_UNIT = re.compile(r"[A-Z][A-Z0-9_]{1,11}")


def units(amount: float | int | str, unit: str) -> dict[str, str]:
    """A value in a unit that is not an ISO 4217 currency (EV-54): points, credits, tokens.

    {"amount": "<decimal string>", "unit": "<CODE>"}. The amount is not rounded here: the edge rounds
    half to even to the decimals the org registered for the unit (PUT /events/units) and warns
    `money_rounded`; an unregistered code is kept and warned `units:unregistered`. A unit is never
    converted to a currency. A number is written as its shortest decimal string (never exponent form),
    a string is kept as written. Raises ValueError on a bad amount or unit code (2 to 12 letters,
    digits or _, starting with a letter).
    ``client.track("purchase", {"order_id": "o1", "gmv": units(12.1234567, "usdc")})``
    """
    u = unit.strip().upper()
    if not _UNIT.fullmatch(u):
        raise ValueError(f"units: {unit!r} is not a unit code")
    if isinstance(amount, bool):
        raise ValueError("units: a bool is not an amount")
    if isinstance(amount, int):
        a = str(amount)
    elif isinstance(amount, float):
        if amount != amount or amount in (float("inf"), float("-inf")):
            raise ValueError(f"units: {amount!r} is not a decimal amount")
        a = format(Decimal(repr(amount)), "f")
        if "." in a:
            a = a.rstrip("0").rstrip(".")
        if a == "-0":
            a = "0"
    else:
        a = amount.strip()
    if not _DECIMAL.match(a):
        raise ValueError(f"units: {amount!r} is not a decimal amount")
    return {"amount": a, "unit": u}


def event_id_from(namespace: str, *parts: str) -> str:
    """A deterministic event id (EV-18): a UUIDv5 whose namespace is UUIDv5(DNS namespace, namespace)
    and whose name is the parts joined with U+001F, as UTF-8. Use the ids of the fact itself as the
    parts (event_id_from("orders", "shop-1", "o-1")) so every system that reports the fact derives
    the same id and the repeats come back `duplicate`. Parts must not contain U+001F."""
    if not isinstance(namespace, str) or namespace == "":
        raise TypeError("event_id_from: namespace must be a non-empty string")
    if not all(isinstance(p, str) for p in parts):
        raise TypeError("event_id_from: parts must be strings")
    return str(uuid.uuid5(uuid.uuid5(uuid.NAMESPACE_DNS, namespace), "\x1f".join(parts)))


_TRACEPARENT = re.compile(r"[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")


def valid_traceparent(v: Any) -> str | None:
    """The value when it is valid W3C trace context (DX-107: lowercase hex, version not ff, trace and
    parent ids not all zero), else None. The edge drops an invalid one, so the SDK never sends it."""
    m = _TRACEPARENT.fullmatch(v) if isinstance(v, str) else None
    if not m or v.startswith("ff-") or not m[1].strip("0") or not m[2].strip("0"):
        return None
    return v


class BatchResult(int):
    """What batch returns: the number of events sent (it is an int), plus the edge's receipt.
    `replayed`: every event was a duplicate, i.e. a retry of a request that already landed.
    `payload_mismatches`: duplicates whose body differs from the first one. `receipt` is the raw
    202 body (None when nothing was sent or the send waits in the offline outbox); `events` its
    per-event receipts, where a duplicate carries payloadMatches, duplicateOf and firstReceivedAt."""

    receipt: dict | None
    replayed: bool
    payload_mismatches: int
    events: list

    def __new__(cls, sent: int, receipt: Any = None):
        self = super().__new__(cls, sent)
        self.receipt = receipt if isinstance(receipt, dict) else None
        r = self.receipt or {}
        self.replayed = bool(r.get("replayed"))
        self.payload_mismatches = int(r.get("payloadMismatches") or 0)
        self.events = list(r.get("events") or [])
        return self


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _uuid7() -> str:
    """The edge requires UUIDv7 event ids (stdlib only has v7 from 3.14)."""
    b = bytearray(int(time.time() * 1000).to_bytes(6, "big") + os.urandom(10))
    b[6] = b[6] & 0x0F | 0x70
    b[8] = b[8] & 0x3F | 0x80
    return str(uuid.UUID(bytes=bytes(b)))


def _envelope(event_id: str, event: str, props: dict, subject: dict, purpose: str,
              identifiers: list | None = None, traceparent: str | None = None) -> Envelope:
    """Proto-JSON event.v1.Envelope. The anonymous id is sent only when there is one: with accountId alone
    the edge stores the event under the account, and an event id never stands in for a subject."""
    scoped = subject.get("propertyIdScoped") or subject.get("anonymousId")
    wire: Subject = {}
    if scoped:
        wire["propertyIdScoped"] = scoped
    if subject.get("accountId"):
        wire["accountId"] = subject["accountId"]
    if identifiers:
        wire["identifiers"] = identifiers
    tp = valid_traceparent(traceparent)
    return {
        "eventId": event_id,
        "eventName": event,
        "schemaVersion": 1,
        "occurredAt": _now(),
        "subject": wire,
        "purposes": [PURPOSES.get(purpose, purpose)],
        "attributes": props,
        "provenance": {"sdk": "bivrotha-py", "sdkVersion": SDK_VERSION},
        **({"traceparent": tp} if tp else {}),
    }


class Bivrotha(AdminMixin):
    def __init__(
        self,
        base_url: str | None = None,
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
        token_url: str = DEFAULT_TOKEN_URL,
        flags_mode: str = "stream",
        offline_dir: str | None = None,
        org: str | None = None,
        api_version: str | None = None,
    ):
        """flags_mode "stream" (default) keeps flags current within seconds via GET /v1/flags/stream
        on a daemon thread started by the first flag call (stop it with close()); "poll" re-reads
        GET /v1/flags every flags_ttl seconds, conditional on the ETag.
        Unset base_url, api_key and property_id come from BIVROTHA_EDGE_URL, BIVROTHA_API_KEY and
        BIVROTHA_PROPERTY_ID (NET_* still work).
        org (default BIVROTHA_ORG) is sent as ?orgId on management calls, for tokens that reach
        several orgs; each management method also takes org= to override it per call.
        environment (dev or staging; prod is the default) also picks the data space of management
        calls, sent as ?environment=.
        api_version is the contract date (YYYY-MM-DD) this client was built against, sent as the
        API-Version header on every call: it asserts a minimum and never selects behaviour (a date
        later than the server's is refused with 400 unknown_version, an older one than the oldest
        kept contract with version_retired)."""
        base_url = base_url or env_default("EDGE_URL") or DEFAULT_EDGE_URL
        if api_key is None and not client_id:
            api_key = env_default("API_KEY")
        property_id = property_id or env_default("PROPERTY_ID")
        if not api_key and not (client_id and client_secret):
            raise ValueError("api_key or client_id+client_secret required")
        # Credential kind by prefix (DX-11): a server SDK takes a bvk_ secret key. Never prints the key.
        if api_key and not api_key.startswith("bvk_"):
            logging.getLogger("bivrotha").warning("api_key: expected a bvk_ secret key")
        self._base = base_url.rstrip("/")
        self._key, self._cid, self._secret = api_key, client_id, client_secret
        self._org = org or env_default("ORG")
        self._api_version = api_version
        self._property = property_id  # set: api_key is a property secret sent as X-Bivrotha-* headers
        self._retries, self._timeout, self._sleep = max_retries, timeout, sleep
        self._open = opener or urllib.request.urlopen
        raw_open = self._open

        def _open_with_ua(req, **kw):  # Cloudflare blocks the default Python-urllib user agent (error 1010)
            if not req.has_header("User-agent"):
                req.add_header("User-agent", f"bivrotha-python/{SDK_VERSION}")
            return raw_open(req, **kw)

        self._open = _open_with_ua
        self._jwt: tuple[str, float] | None = None
        self._consent: frozenset[str] | None = None  # None = unset = denied
        # Flags ruleset v2, fetched once and re-read every flags_ttl seconds (evaluated in-process).
        self._flags_ttl, self._env_override = flags_ttl, environment
        self._flags: tuple[dict[str, dict], str | None, float] | None = None
        self._etag = ""
        self._token_url, self._flags_mode = token_url, flags_mode
        self._stream: threading.Thread | None = None
        self._stream_live = False
        self._closed = threading.Event()
        self._exposed: dict[str, None] = {}
        # Offline outbox: sends that fail transiently are kept on disk and replayed in order.
        self._outbox = os.path.join(offline_dir, "bivrotha-outbox.jsonl") if offline_dir else None
        self._outbox_lock = threading.Lock()
        self._tl = threading.local()  # Retry-After of the last failed response, per thread

    def set_consent(self, purposes: Iterable[str]) -> None:
        self._consent = frozenset(purposes)

    def _allowed(self, purpose: str) -> bool:
        return self._consent is not None and purpose in self._consent

    def _request(self, req: urllib.request.Request) -> tuple[int, bytes]:
        try:
            with self._open(req, timeout=self._timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            self._tl.retry_after = e.headers.get("retry-after") if e.headers else None
            return e.code, e.read()

    def _request_etag(self, req: urllib.request.Request) -> tuple[int, bytes, str]:
        try:
            with self._open(req, timeout=self._timeout) as r:
                h = getattr(r, "headers", None)
                return r.status, r.read(), (h.get("etag") if h else None) or ""
        except urllib.error.HTTPError as e:
            return e.code, e.read(), ""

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
            self._token_url, data=body, method="POST",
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
            wait = 0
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
                if self._api_version:
                    headers["api-version"] = self._api_version
                req = urllib.request.Request(path if path.startswith("https://") or path.startswith("http://") else self._base + path, data=data, method=method, headers=headers)
                self._tl.retry_after = None
                status, raw = self._request(req)
            except (urllib.error.URLError, OSError):
                if last:
                    raise
                status, raw, wait = 0, b"", 0.0
            else:
                if status < 300:
                    return json.loads(raw) if raw and status != 204 else None
                err = _http_error(status, raw.decode(errors="replace"), getattr(self._tl, "retry_after", None))
                if not err.retryable or last:
                    raise err
                wait = err.retry_after or 0
            self._sleep(max(wait, random.random() * min(5.0, 0.1 * 2**attempt)))

    #: The incoming request's traceparent, set by for_request; attached to every event tracked through it.
    _request_traceparent: str | None = None

    def for_request(self, traceparent: str | None) -> "Bivrotha":
        """A view of this client for one incoming request (DX-107): pass the request's `traceparent`
        header and every event tracked through the returned client carries it (a per-event
        `traceparent` wins; an invalid header is ignored). Shares consent, token and connection."""
        c = copy.copy(self)
        c._request_traceparent = valid_traceparent(traceparent) or self._request_traceparent
        return c

    def track(self, event: str, props: dict | None = None, subject: dict | None = None,
              purpose: str = DEFAULT_PURPOSE, traceparent: str | None = None) -> bool:
        """Returns False (and sends nothing) when the purpose is not consented. The key is reused across retries.
        `traceparent`: W3C trace context sent as the event's `traceparent` when valid (else the
        request's, see for_request); an invalid value is not sent, the event still is."""
        if not self._allowed(purpose):
            return False
        eid = _uuid7()
        self._deliver(routes.EVENTS, _envelope(eid, event, props or {}, subject or {}, purpose,
                                               traceparent=valid_traceparent(traceparent) or self._request_traceparent), eid)
        return True

    def batch(self, events: list[dict], defaults=None, atomic: bool = False) -> BatchResult:
        """Each item: event, props?, subject?, purpose?, traceparent?. Returns how many were sent
        (an int), with `replayed` and `payload_mismatches` of the receipt on it.
        `defaults`: fields the events share, sent once and applied by the edge to each event that
        lacks them (EV-20): subject, purposes, context, sentAt, consentRef, provenance, test.
        `atomic`: all or nothing (?atomic=1): one rejected event fails the call and nothing is stored."""
        items = [
            _envelope(_uuid7(), e["event"], e.get("props") or {}, e.get("subject") or {},
                      e.get("purpose") or DEFAULT_PURPOSE,
                      traceparent=valid_traceparent(e.get("traceparent")) or self._request_traceparent)
            for e in events
            if self._allowed(e.get("purpose") or DEFAULT_PURPOSE)
        ]
        receipt = None
        if items:
            receipt = self._deliver(routes.BATCH + ("?atomic=1" if atomic else ""),
                                    {"events": items, **({"defaults": defaults} if defaults else {})},
                                    str(uuid.uuid4()))
        return BatchResult(len(items), receipt)

    def identify(self, account_id: str | None = None, anonymous_id: str | None = None,
                 contact: dict | None = None, traits: dict | None = None,
                 purpose: str = DEFAULT_PURPOSE) -> bool:
        if not self._allowed(purpose):
            return False
        subject = {k: v for k, v in (("accountId", account_id), ("anonymousId", anonymous_id)) if v}
        ids = [{"kind": k, "value": v} for k, v in normalize_contact(contact or {}).items()]
        eid = _uuid7()
        self._deliver(routes.IDENTIFY,
                      _envelope(eid, "identify", traits or {}, subject, purpose, ids), eid)
        return True

    def revoke(self, subject: str, purposes: Iterable[str] | None = None,
               erase: bool = False) -> dict | None:
        """Withdraws purposes (all when omitted) for a subject: collection stops and derived data is
        dropped. erase=True also deletes the subject's raw events, like a deletion request."""
        body: dict[str, Any] = {"subject": subject}
        if purposes is not None:
            body["purposes"] = [PURPOSES.get(p, p) for p in purposes]
        if erase:
            body["erase"] = True
        return self._send("POST", routes.CONSENT_REVOKE, body, str(uuid.uuid4()))

    def consent_get(self, subject: str) -> dict:
        """Stored consent of the person the subject belongs to (all linked ids): {subject, ids, found,
        purposes, denied, answers, receipts}."""
        return self._send("GET", routes.CONSENT.replace("{subject}", urllib.parse.quote(subject, safe="")))

    def get_tombstone(self, subject: str, org: str | None = None) -> dict:
        """GET /consent/tombstones: the erase tombstone of a subject (active or lifted)."""
        return self._send("GET", self._mgmt("/consent/tombstones", {"subject": subject}, org))

    def lift_tombstone(self, subject: str, reason: str, org: str | None = None) -> dict:
        """DELETE /consent/tombstones: lifts the tombstone; the reason is kept in the audit log."""
        return self._send("DELETE", self._mgmt("/consent/tombstones", {"subject": subject}, org), {"reason": reason})

    def _deliver(self, path: str, body: Any, idem: str) -> Any:
        """POST with retries; with offline_dir set, a transient failure is kept on disk instead of
        raised (the idempotency key travels with it, so a replay never double-counts)."""
        try:
            receipt = self._send("POST", path, body, idem)
        except (BivrothaError, OSError) as e:
            if self._outbox is None or (isinstance(e, BivrothaError) and not e.retryable):
                raise
            with self._outbox_lock, open(self._outbox, "a", encoding="utf-8") as f:
                f.write(json.dumps({"path": path, "body": body, "idem": idem}) + "\n")
            return None
        self._note_receipt(receipt)
        self.flush_offline()
        return receipt

    #: Warnings of the last 202 receipt: [{eventId, path, rule}]. rule "no_stored_consent" means the
    #: subject has no stored consent, so the engine drops the event's purposes (except security).
    #: rule "name_normalised" means the edge stored the event under its normalised name
    #: ("Order Completed" -> order_completed); the name you sent is in attributes.$original_name.
    warnings: list = []

    def _note_receipt(self, receipt: Any) -> None:
        self.warnings = list(receipt.get("warnings") or []) if isinstance(receipt, dict) else []
        for w in self.warnings:
            logging.getLogger("bivrotha").warning("event %s: %s (%s)", w.get("eventId"), w.get("rule"), w.get("path"))

    def flush_offline(self) -> int:
        """Replays the offline outbox in order; stops at the first transient failure. A permanent
        4xx drops that entry. Returns the number of entries still waiting."""
        if self._outbox is None or not os.path.exists(self._outbox):
            return 0
        with self._outbox_lock:
            with open(self._outbox, encoding="utf-8") as f:
                items = [json.loads(line) for line in f if line.strip()]
            left = []
            for i, it in enumerate(items):
                try:
                    self._send("POST", it["path"], it["body"], it["idem"])
                except BivrothaError as e:
                    if e.retryable:
                        left = items[i:]
                        break
                except OSError:
                    left = items[i:]
                    break
            tmp = self._outbox + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(json.dumps(x) + "\n" for x in left)
            os.replace(tmp, self._outbox)
            return len(left)

    def features(self, subject: str, patterns: list[str], purpose: str) -> dict:
        q = urllib.parse.urlencode({"keys": ",".join(patterns), "purpose": purpose}, safe=",*")
        return self._send("GET", routes.PROFILE_FEATURES.replace("{subject}", urllib.parse.quote(subject, safe="")) + f"?{q}")

    def profile(self, subject: str, purpose: str = "personalization",
                include: Iterable[str] | None = None, keys: Iterable[str] | None = None,
                explain: bool = False) -> dict:
        """The profile document (PRO-1). An unknown subject is {"known": False}, not an error.
        explain=True adds why each value is there (PRO-4)."""
        q: dict = {"purpose": purpose}
        if include:
            q["include"] = ",".join(include)
        if keys:
            q["keys"] = ",".join(keys)
        if explain:
            q["explain"] = "1"
        path = routes.PROFILE.replace("{subject}", urllib.parse.quote(subject, safe=""))
        try:
            return self._send("GET", path + "?" + urllib.parse.urlencode(q, safe=",*")) or {}
        except BivrothaError as e:
            if e.status == 404:
                return {"known": False}
            raise

    def alias(self, anonymous_id: str, account_id: str,
              purpose: str = "personalization") -> dict | None:
        """Joins an anonymous id to an account at login (ID-2) and says what happened:
        {profileId, merged, accountWasKnown, eventsMoved}. None without consent.
        A shared-device clash raises BivrothaError 409 identity_conflict."""
        if not self._allowed(purpose):
            return None
        return self._send("POST", routes.ALIAS,
                          {"anonymousId": anonymous_id, "accountId": account_id})

    def alias_batch(self, pairs: list[dict], dry_run: bool = False,
                    purpose: str = "personalization") -> dict | None:
        """Joins many anonymous ids to accounts (POST /v1/alias/batch), 1000 pairs per request: longer
        lists are sent in chunks and the answers joined, `index` counting over the whole list. Each
        pair ({anonymousId, accountId, observedAt?}; observedAt a datetime or RFC 3339 string, not in
        the future) is answered on its own, so a conflict in one never fails the others. With
        dry_run nothing is changed and each row says what would happen. Returns {results, counts,
        dryRun}; None without personalization consent (nothing is sent), like alias."""
        if not self._allowed(purpose):
            return None
        out: dict = {"results": [], "dryRun": dry_run,
                     "counts": dict.fromkeys(("merged", "linked", "noop", "denied", "conflict", "frozen", "invalid"), 0)}
        for i in range(0, len(pairs), 1000):
            wire = []
            for p in pairs[i:i + 1000]:
                w = {"anonymousId": p["anonymousId"], "accountId": p["accountId"]}
                if p.get("observedAt") is not None:
                    at = p["observedAt"]
                    w["observedAt"] = at.isoformat() if isinstance(at, datetime) else at
                wire.append(w)
            r = self._send("POST", routes.ALIAS_BATCH, {"pairs": wire, **({"dryRun": True} if dry_run else {})}) or {}
            out["results"] += [{**x, "index": x["index"] + i} for x in r.get("results") or []]
            for k, n in (r.get("counts") or {}).items():
                out["counts"][k] = out["counts"].get(k, 0) + n
        return out

    def event_fate(self, event_id: str) -> dict:
        """Did it arrive: {event: {id, status, reason?, ...}} (accepted, quarantined, dropped)."""
        return self._send("GET", routes.EVENT_FATE.replace(
            "{id}", urllib.parse.quote(event_id, safe="")))

    def _mgmt(self, path: str, q: dict | None = None, org: str | None = None) -> str:
        # Admin routes live on the management app, the host the token URL points at.
        base = self._token_url.split("/api/oauth/token")[0].rstrip("/")
        # `environment` selects the data space (prod is the default and is not sent); a per-call value wins.
        env = self._env_override if self._env_override != "prod" else None
        q = {k: v for k, v in {"orgId": org or self._org, "environment": env, **(q or {})}.items() if v is not None}
        return f"{base}/api/v1{path}" + ("?" + urllib.parse.urlencode(q) if q else "")

    def paginate(self, path: str, query: dict | None = None, org: str | None = None) -> Iterator[dict]:
        """Every item of a management list (`/audiences`, `/aspects`, ...), fetched lazily page by page
        until nextCursor is null. The query (sort, limit, search, filter[field]) is kept; not mutated."""
        q = dict(query or {})
        while True:
            page = self._send("GET", self._mgmt(path, q, org)) or {}
            yield from next((page[k] for k in ("items", "rows", "members", "nodes", "profiles") if k in page), [])
            nxt = page.get("nextCursor") or page.get("next")  # profile export answers `next`
            if not nxt:
                return
            q["cursor"] = nxt

    @property
    def jobs(self) -> "Jobs":
        """Management jobs: list, get, cancel, wait."""
        return Jobs(self)

    @property
    def aspects(self) -> "Aspects":
        """The aspect catalogue: list, all, get, domains, set_override, clear_override."""
        return Aspects(self)

    def billing(self, org: str | None = None) -> dict:
        """GET /billing: plan, period, usage and devLookups {used, limit}."""
        return self._send("GET", self._mgmt("/billing", org=org))

    def install_vocabulary(self, version: str = "v1", merge: bool = False, org: str | None = None,
                           pack: str | None = None) -> dict:
        """POST /schemas/vocabulary: {vocabulary, events:[{eventName, status, error?}]}. merge=True also
        adds the vocabulary's missing optional fields to events the org already registered; `pack` installs
        one named pack (core, app_lifecycle, live_commerce, marketplace)."""
        return self._send("POST", self._mgmt("/schemas/vocabulary", {
            "version": version, "merge": "true" if merge else None, "pack": pack}, org))

    def recommend_bulk_download(self, id: str, org: str | None = None) -> list[dict]:
        """The rows of a done bulk run, read from the NDJSON of its result link (no credential is sent
        to it). Raises `bulk_not_done` while the run has no link."""
        run = self.recommend_bulk_get(id, org=org)
        if not run.get("resultUrl"):
            raise BivrothaError(409, json.dumps({"error": "bulk_not_done", "message": f"run {id} is {run.get('status')}"}))
        status, raw = self._request(urllib.request.Request(run["resultUrl"], method="GET"))
        if status >= 300:
            raise BivrothaError(status, f"bulk results: HTTP {status}")
        return [json.loads(l) for l in raw.decode().split("\n") if l.strip()]

    def delete_events(self, subject: str | None = None, event_id: str | None = None,
                      start: str | None = None, end: str | None = None,
                      event_name: str | None = None, dry_run: bool = False,
                      org: str | None = None) -> dict:
        """DELETE /events by subject, id or time range (EV-10); dry_run counts without deleting."""
        if not (subject or event_id or start or end):
            raise ValueError("subject, event_id or a time range required")
        return self._send("DELETE", self._mgmt("/events", {
            "subject": subject, "eventId": event_id, "from": start, "to": end,
            "eventName": event_name, "propertyId": self._property,
            "dryRun": "true" if dry_run else None}, org), idem=_uuid7())

    def refund(self, event_id: str, reason: str, amount: str | None = None,
               currency: str | None = None, org: str | None = None) -> dict:
        """POST /events/refunds: full refund when amount (a decimal string) is omitted (EV-10)."""
        body = {k: v for k, v in (("eventId", event_id), ("reason", reason), ("amount", amount),
                                  ("currency", currency)) if v is not None}
        return self._send("POST", self._mgmt("/events/refunds", org=org), body, idem=_uuid7())

    def refunds(self, event_id: str | None = None, org: str | None = None) -> dict:
        """GET /events/refunds, optionally for one purchase."""
        return self._send("GET", self._mgmt("/events/refunds", {"eventId": event_id}, org))

    def catalog_upsert(self, items: list[dict], catalog: str = "default", mode: str = "upsert",
                       org: str | None = None, effects: str | None = None) -> dict:
        """PUT /catalogs/items in chunks of 1000. mode "replace" over more than one chunk uses a
        replace session (REC-3): nothing is deleted until commit; a failed chunk aborts it.
        effects "profile_only" or "none" (MK-44) stores the items without letting their changes start
        journeys (a history load); "all" or None sends nothing."""
        if not items:
            return {"upserted": 0}
        url = self._mgmt("/catalogs/items", org=org)
        rurl = lambda sub, q=None: self._mgmt("/catalogs/items/replace" + sub, q, org)  # noqa: E731
        rid = None
        if mode == "replace" and len(items) > 1000:
            rid = self._send("POST", rurl(""), {"catalog": catalog}, idem=_uuid7())["replaceId"]
        upserted, deleted = 0, None
        try:
            for i in range(0, len(items), 1000):
                body = {"catalog": catalog, "mode": mode, "items": items[i:i + 1000]}
                if rid:
                    body["replaceId"] = rid
                if effects in ("profile_only", "none"):
                    body["effects"] = effects
                r = self._send("PUT", url, body, idem=_uuid7()) or {}
                upserted += r.get("upserted", 0)
                deleted = r.get("deleted", deleted)
            if rid:
                deleted = self._send("POST", rurl("/commit"),
                                     {"catalog": catalog, "replaceId": rid}, idem=_uuid7())["deleted"]
        except Exception:
            if rid:
                try:
                    self._send("DELETE", rurl("", {"replaceId": rid}))
                except Exception:
                    pass
            raise
        return {"upserted": upserted} if deleted is None else {"upserted": upserted, "deleted": deleted}

    def catalog_import(self, url: str, org: str | None = None, **options: Any) -> dict:
        """POST /catalogs/items/import (RC-27): queues an import of the file at `url`. The options
        (catalog, format, compression, mode, replaceId, maxRejects, effects) are posted as given."""
        return self._send("POST", self._mgmt("/catalogs/items/import", org=org),
                          {"url": url, **options}, idem=_uuid7())

    def catalog_delete(self, ids: list[str], catalog: str = "default", reason: str | None = None,
                       org: str | None = None) -> dict:
        """DELETE /catalogs/items by ids in chunks of 1000. reason "sold" (MK-44) logs each delete as a
        sale, which starts the journeys whose entry is a sold change; the default "removed" starts none."""
        deleted = 0
        for i in range(0, len(ids), 1000):
            body = {"catalog": catalog, "ids": ids[i:i + 1000], **({"reason": "sold"} if reason == "sold" else {})}
            deleted += (self._send("DELETE", self._mgmt("/catalogs/items", org=org), body, idem=_uuid7()) or {}).get("deleted", 0)
        return {"catalog": catalog, "deleted": deleted}

    def catalog_changes(self, catalog: str | None = None, kind: str | None = None,
                        after: int | None = None, limit: int | None = None, org: str | None = None) -> dict:
        """GET /catalogs/changes (MK-44): what the catalog log detected (created, price_dropped,
        back_in_stock, sold, ...), oldest first. Page with `after`; `nextAfter` is set while more follow."""
        q = {"catalog": catalog, "kind": kind, "after": after, "limit": limit}
        return self._send("GET", self._mgmt("/catalogs/changes", {k: v for k, v in q.items() if v is not None}, org))

    def catalog_offers_get(self, item_id: str, catalog: str = "default", org: str | None = None) -> dict:
        """GET /catalogs/offers (MK-72): the listings (one per channel, each with its own url, price and
        availability) of one item, with the item's availability. 404 when the item does not exist."""
        return self._send("GET", self._mgmt("/catalogs/offers", {"catalog": catalog, "id": item_id}, org))

    def catalog_offers_put(self, item_id: str, offers: list[dict], catalog: str = "default",
                           org: str | None = None) -> dict:
        """PUT /catalogs/offers: replaces the item's offers (at most 32; [] removes them) and returns
        the item's offers and availability. An offer is {"channel", "externalId"?, "url"?, "price"?,
        "currency"?, "available"?, "listedAt"?}."""
        return self._send("PUT", self._mgmt("/catalogs/offers", org=org),
                          {"catalog": catalog, "id": item_id, "offers": offers}, idem=_uuid7())

    def catalog_offers_delete(self, item_id: str, channel: str, catalog: str = "default",
                              external_id: str | None = None, org: str | None = None) -> dict:
        """DELETE /catalogs/offers: removes the item's offers on one channel, or only the one with
        `external_id`; 404 when there are none. Returns {catalog, id, channel, removed}."""
        q = {"catalog": catalog, "id": item_id, "channel": channel, "externalId": external_id}
        return self._send("DELETE", self._mgmt("/catalogs/offers", q, org), idem=_uuid7())

    def catalog_offer_channels(self, catalog: str = "default", org: str | None = None) -> dict:
        """GET /catalogs/offers without an id: the channels a catalog's offers are on, with how many
        offers each holds and how many are available."""
        return self._send("GET", self._mgmt("/catalogs/offers", {"catalog": catalog}, org))

    def recent_events(self, status: str | None = None, subject: str | None = None,
                      limit: int | None = None) -> dict:
        """Newest events of the property in any lane, by status and subject (P0-3)."""
        q = {k: v for k, v in (("status", status), ("subject", subject), ("limit", limit)) if v}
        path = routes.EVENTS + ("?" + urllib.parse.urlencode(q) if q else "")
        return self._send("GET", path)

    def visitor_token(self, subject: str, ttl_seconds: int | None = None) -> dict:
        """Mint a visitor token (PRO-6) for the anonymous visitor this server served: their browser
        sends it as X-Bivrotha-Visitor to read or change only that visitor's profile.
        Returns {token, header, subject, expiresAt}. ttl_seconds: 60 to 2592000 (default 24h)."""
        body: dict = {"subject": subject}
        if ttl_seconds is not None:
            body["ttlSeconds"] = ttl_seconds
        return self._send("POST", routes.VISITOR_TOKENS, body)

    def preference_history(self, subject: str, limit: int = 100) -> dict:
        """Who or what set each preference value, newest first (stated, inferred or network)."""
        s = urllib.parse.quote(subject, safe="")
        return self._send("GET", routes.PREFERENCE_HISTORY.replace("{subject}", s) + f"?limit={int(limit)}")

    def set_group(self, group_id: str, kind: str | None = None, traits: dict | None = None,
                  members: list[dict] | None = None, add_members: list[dict] | None = None,
                  remove_members: list[dict] | None = None) -> dict:
        """Account or group profile (PRO-12): traits merge, `members` replaces the list,
        `add_members` / `remove_members` change it. Members are {"subject": ..., "role": ...}."""
        body = {"kind": kind, "traits": traits, "members": members,
                "addMembers": add_members, "removeMembers": remove_members}
        path = routes.GROUP.replace("{group}", urllib.parse.quote(group_id, safe=""))
        return self._send("PUT", path, {k: v for k, v in body.items() if v is not None})

    def get_group(self, group_id: str, purpose: str | None = None, after: str | None = None,
                  limit: int | None = None) -> dict:
        """The group rolled up from its members' consent-gated documents (default analytics)."""
        q = urllib.parse.urlencode({k: v for k, v in
                                    {"purpose": purpose, "after": after, "limit": limit}.items()
                                    if v is not None})
        path = routes.GROUP.replace("{group}", urllib.parse.quote(group_id, safe=""))
        return self._send("GET", f"{path}?{q}" if q else path)

    def recommend(self, slot: str | None = None, catalog: str | None = None, subject: str | None = None,
                  limit: int | None = None, purpose: str | None = None, **body) -> dict:
        """The one recommend body (docs/recommendations.md). Extra keyword arguments are sent as-is:
        strategy, itemId, segmentId, candidateIds, candidates, seenIds, filters, rules, fields.
        candidates: [{"id", "brand", "size", "category", "price" (number or {"amount", "currency"}), ...}].
        filters: channels (MK-72: items listed on a channel; each carries "offer"), priceMin, priceMax, currency, categories, brands, owners, locale, attributes and
        excludeAttributes (a value, an any-of list or a range {"gte", "gt", "lte", "lt"}), excludeOwners,
        excludeBrands, excludeCategories, createdSince (RFC 3339), hasImage, inStock, excludeSeen,
        excludePurchased, excludeIds, knownOnly (see `RecommendFilters`).
        The response's "removed" lists [{"id", "reason", "by"?}] for candidates left out (seen, viewed,
        hidden by hidden_owners, ...); strategy="from_followed" ranks the owners the person follows.
        An item's reason has `owner` for the followed_owner code."""
        req = {k: v for k, v in body.items() if v is not None}
        for k, v in (("slot", slot), ("catalog", catalog), ("subject", subject), ("limit", limit), ("purpose", purpose)):
            if v is not None:
                req[k] = v
        return self._send("POST", routes.RECOMMEND, req)

    def list_group_proposals(self, *, kind: str | None = None, status: str | None = None,
                             limit: int | None = None, cursor: str | None = None) -> dict:
        """Groups proposed from people who share a postal address or payment fingerprint, oldest first
        (GET /v1/groups/proposals, server credential): {"proposals": [...], "nextCursor"}. `status` is
        proposed | accepted | dismissed | all. Off until the organization turns group proposals on."""
        q = {k: v for k, v in (("kind", kind), ("status", status), ("limit", limit), ("cursor", cursor)) if v is not None}
        return self._send("GET", "/v1/groups/proposals" + ("?" + urllib.parse.urlencode(q) if q else ""))

    def decide_group_proposal(self, proposal_id: str, action: str, *, group_id: str | None = None,
                              actor: str | None = None) -> dict:
        """Accepts or dismisses a proposal (action "accept" | "dismiss"): {"id", "status", "groupId"}.
        Deciding twice the same way is answered again; the other way is a 409."""
        body = {"action": action} if group_id is None else {"action": action, "groupId": group_id}
        q = "?" + urllib.parse.urlencode({"actor": actor}) if actor else ""
        return self._send("POST", "/v1/groups/proposals/" + urllib.parse.quote(proposal_id, safe="") + q, body)

    def lookalike(self, context: dict | None = None, *, subject: dict | None = None, consent: dict | None = None,
                  scope: str | None = None, outcomes: list[str] | None = None, explain: bool | None = None) -> dict:
        """What visitors like this one went on to do (POST /v1/lookalike, docs/lookalikes.md): conversion,
        AOV, categories, next items, channel, send hour, over >= 50 similar past visitors; no ids. Works from
        `context` alone for a visitor never seen before. Nothing is attached for you."""
        body = {"subject": subject, "context": context, "consent": consent, "scope": scope,
                "outcomes": outcomes, "explain": explain}
        return self._send("POST", routes.LOOKALIKE, {k: v for k, v in body.items() if v is not None})

    def lookalike_score(self, seed: str, *, subject: dict | None = None, context: dict | None = None,
                       explain: bool | None = None) -> dict:
        """Similarity to a seed (segment, audience, list, `best_customers`): {"score", "percentile"}."""
        if not seed:
            raise ValueError("lookalike_score: seed is required")
        body = {"seed": seed, "subject": subject, "context": context, "explain": explain}
        return self._send("POST", routes.LOOKALIKE_SCORE, {k: v for k, v in body.items() if v is not None})

    # Stated preferences (PREF-1): inference never overwrites them.

    def _pref_path(self, subject: str) -> str:
        return routes.PROFILE_PREFERENCES.replace("{subject}", urllib.parse.quote(subject, safe=""))

    def get_preferences(self, subject: str) -> dict:
        return self._send("GET", self._pref_path(subject)) or {}

    def set_preferences(self, subject: str, values: dict) -> bool:
        """`None` as a value clears that key. Needs the personalization purpose."""
        if not self._allowed("personalization"):
            return False
        self._send("PUT", self._pref_path(subject), {"values": values}, _uuid7())
        return True

    def clear_preferences(self, subject: str) -> dict:
        return self._send("DELETE", self._pref_path(subject)) or {}

    def _add_pref(self, subject: str, key: str, add: str | Iterable[str]) -> bool:
        extra = [x for x in ([add] if isinstance(add, str) else add) if isinstance(x, str) and x]
        if not extra:
            return False
        cur = ((self.get_preferences(subject).get("preferences") or {}).get(key) or {}).get("value")
        prev = [x for x in cur if isinstance(x, str)] if isinstance(cur, list) else []
        return self.set_preferences(subject, {key: list(dict.fromkeys(prev + extra))})

    def set_sizes(self, subject: str, sizes: list[SizeEntry]) -> bool:
        """Sets the `sizes` preference: the person's sizes per garment domain and sizing system."""
        return self.set_preferences(subject, {"sizes": list(sizes)})

    def not_interested(self, subject: str, ids: str | Iterable[str]) -> bool:
        """Recommendations exclude these interests / item ids (`not_interested`)."""
        return self._add_pref(subject, "not_interested", ids)

    def hide_brand(self, subject: str, brands: str | Iterable[str]) -> bool:
        """Recommendations never show items of these brands (`hidden_brands`)."""
        return self._add_pref(subject, "hidden_brands", brands)

    def hide_owner(self, subject: str, owners: str | Iterable[str]) -> bool:
        """Recommendations never show items of these owners (sellers, authors; `hidden_owners`, up to 5,000)."""
        return self._add_pref(subject, "hidden_owners", owners)

    _FOLLOW_KEYS = {"owner": "followed_owners", "brand": "followed_brands",
                    "category": "followed_categories"}

    def _follow_key(self, kind: str) -> str:
        try:
            return self._FOLLOW_KEYS[kind]
        except KeyError:
            raise ValueError("follow: kind must be owner, brand or category") from None

    def follow(self, subject: str, kind: str, ids: str | Iterable[str]) -> bool:
        """Follows owners, brands or categories (`followed_owners`, `followed_brands`,
        `followed_categories`, up to 5,000 each): the from_followed strategy and a recommend rule
        with `preference` read them for a person who consented to recommendations."""
        return self._add_pref(subject, self._follow_key(kind), ids)

    def unfollow(self, subject: str, kind: str, ids: str | Iterable[str]) -> bool:
        """Stops following: removes the ids from the list `follow` wrote."""
        key = self._follow_key(kind)
        drop = {x for x in ([ids] if isinstance(ids, str) else ids) if isinstance(x, str) and x}
        if not drop:
            return False
        cur = ((self.get_preferences(subject).get("preferences") or {}).get(key) or {}).get("value")
        kept = [x for x in cur if isinstance(x, str) and x not in drop] if isinstance(cur, list) else []
        return self.set_preferences(subject, {key: kept or None})

    # Profile change feed (PRO-10).

    def changes(self, after: str | None = None, subject: str | None = None,
                limit: int | None = None, names: str | None = None) -> dict:
        """Changes after `after`: {changes: [...], next}. names="legacy" gives segment_* kinds."""
        q = {k: v for k, v in (("names", names), ("after", after), ("subject", subject),
                               ("limit", limit)) if v}
        return self._send("GET", routes.PROFILE_CHANGES + "?" + urllib.parse.urlencode(q))

    def change_stream(self, after: str | None = None, subject: str | None = None,
                      stop: threading.Event | None = None):
        """Yields changes from the SSE stream, reconnecting from the last id with jittered
        backoff until `stop` is set. Auth errors (4xx other than 429) raise."""
        backoff = 1.0
        while not (stop and stop.is_set()):
            q = {k: v for k, v in (("after", after), ("subject", subject)) if v}
            headers = {**self._auth_headers(), "accept": "text/event-stream"}
            req = urllib.request.Request(
                self._base + routes.PROFILE_CHANGES_STREAM + "?" + urllib.parse.urlencode(q),
                headers=headers)
            try:
                with self._open(req, timeout=max(self._timeout, 90.0)) as r:
                    for ev in read_sse(r):
                        if stop and stop.is_set():
                            return
                        if ev["event"] != "change":
                            continue
                        ch = json.loads(ev["data"])
                        after = ev["id"] or str(ch.get("id", ""))
                        backoff = 1.0
                        yield ch
            except urllib.error.HTTPError as e:
                if 400 <= e.code < 500 and e.code != 429:
                    raise _http_error(e.code, e.read().decode(errors="replace")) from e
            except (urllib.error.URLError, OSError):
                pass
            if stop and stop.wait(backoff / 2 + random.random() * backoff):
                return
            if not stop:
                self._sleep(backoff / 2 + random.random() * backoff)
            backoff = min(backoff * 2, 30.0)

    # Flags (FLG-1..6): local evaluation of ruleset v2, same results as the engine and sdk/node.

    def _auth_headers(self) -> dict[str, str]:
        pin = {"api-version": self._api_version} if self._api_version else {}
        if self._property:
            return {**pin, "x-bivrotha-property": self._property, "x-bivrotha-secret": self._key or ""}
        return {**pin, "authorization": f"Bearer {self.token()}"}

    def refresh_flags(self) -> dict[str, dict]:
        """Fetches the property's flag document now, conditional on the last ETag."""
        headers = self._auth_headers()
        if self._etag and self._flags is not None:
            headers["if-none-match"] = self._etag
        status, raw, etag = self._request_etag(urllib.request.Request(
            self._base + routes.FLAGS, method="GET", headers=headers))
        if status == 304 and self._flags is not None:
            self._flags = (self._flags[0], self._flags[1], time.monotonic())
            return self._flags[0]
        if status >= 300:
            raise _http_error(status, raw.decode(errors="replace"))
        return self._apply_flags(json.loads(raw) if raw else {}, etag)

    def _apply_flags(self, doc: dict, etag: str) -> dict[str, dict]:
        flags = {f["key"]: f for f in doc.get("flags") or []}
        self._flags = (flags, doc.get("environment"), time.monotonic())
        self._etag = etag
        return flags

    def close(self) -> None:
        """Stops the flag stream. The client stays usable (TTL re-reads)."""
        self._closed.set()

    def _start_stream(self) -> None:
        if self._stream is None and self._flags_mode == "stream" and not self._closed.is_set():
            self._stream = threading.Thread(target=self._stream_loop, daemon=True,
                                            name="bivrotha-flags")
            self._stream.start()

    def _stream_loop(self) -> None:
        backoff = 1.0
        while not self._closed.is_set():
            try:
                if self._stream_once():
                    backoff = 1.0
            except Exception:  # noqa: BLE001 - reconnect on any failure
                pass
            self._stream_live = False
            # The server closes streams every few minutes on purpose; reconnect with jitter.
            if self._closed.wait(backoff / 2 + random.random() * backoff):
                return
            backoff = min(backoff * 2, 30.0)

    def _stream_once(self) -> bool:
        headers = {**self._auth_headers(), "accept": "text/event-stream"}
        if self._etag:
            headers["last-event-id"] = self._etag
        req = urllib.request.Request(self._base + routes.FLAGS_STREAM, headers=headers)
        healthy = False
        # The server pings well inside this read timeout; a silent socket is treated as dead.
        with self._open(req, timeout=max(self._timeout, 90.0)) as r:
            if r.status != 200:
                return False
            self._stream_live = True
            for ev in read_sse(r):
                if self._closed.is_set():
                    break
                if ev["event"] == "flags":
                    self._apply_flags(json.loads(ev["data"]), ev["id"])
                    healthy = True
        return healthy

    def _ruleset(self) -> tuple[dict[str, dict], str | None]:
        self._start_stream()
        # While the stream is connected it pushes every change; the TTL re-read is the fallback.
        stale = self._flags is not None and not self._stream_live and \
            time.monotonic() - self._flags[2] >= self._flags_ttl
        if self._flags is None or stale:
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
            self._expose(key, d["variant"], subject, int(f.get("epoch") or 0))
        return {**d, "reason": "evaluated" if d["exposure"] else "default"}

    def _expose(self, key: str, variant: str, subject: str, epoch: int = 0) -> None:
        # AJ-83: the epoch is raised when an experiment on the flag starts or resumes; a new one sends again
        k = f"{key}\0{variant}\0{subject}\0{epoch}"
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


class Aspects:
    def __init__(self, client: Bivrotha):
        self._c = client

    def list(self, search: str | None = None, domain: str | None = None, sensitivity: str | None = None,
             limit: int | None = None, cursor: str | None = None, org: str | None = None,
             type: str | list | None = None, origin: str | None = None) -> dict:
        """One page: {items, total, nextCursor}. `type` is one value type or a list (comma-joined);
        origin "org" keeps only the org's own aspects."""
        return self._c._send("GET", self._c._mgmt("/aspects", {
            "search": search, "domain": domain, "sensitivity": sensitivity, "limit": limit, "cursor": cursor,
            "type": _q(type) if type is not None else None, "origin": origin}, org))

    def all(self, search: str | None = None, domain: str | None = None, sensitivity: str | None = None,
            limit: int | None = None, org: str | None = None) -> Iterator[dict]:
        """Every matching aspect, paged lazily."""
        q = {"search": search, "domain": domain, "sensitivity": sensitivity, "limit": limit}
        return self._c.paginate("/aspects", {k: v for k, v in q.items() if v is not None}, org)

    def get(self, key: str, depth: int | None = None, org: str | None = None,
            types: str | list | None = None, min_weight: float | None = None) -> dict:
        """One aspect with relations {out, in} and graph {nodes, edges} (depth 1 or 2); `types` narrows
        the relation kinds, `min_weight` the edges."""
        return self._c._send("GET", self._c._mgmt("/aspects/" + urllib.parse.quote(key, safe=""), {
            "depth": depth, "types": _q(types) if types is not None else None, "minWeight": min_weight}, org))

    def domains(self, org: str | None = None) -> dict:
        return self._c._send("GET", self._c._mgmt("/aspects/domains", org=org))

    def set_override(self, key: str, override: dict, org: str | None = None) -> dict:
        """override: {disabled?, label?, purposes?, explicitConsent?} (None resets a field)."""
        return self._c._send("PUT", self._c._mgmt(f"/aspects/{urllib.parse.quote(key, safe='')}/override", org=org), override)

    def clear_override(self, key: str, org: str | None = None) -> None:
        self._c._send("DELETE", self._c._mgmt(f"/aspects/{urllib.parse.quote(key, safe='')}/override", org=org))


class Jobs:
    """Long-running management operations (imports, exports, bulk requests): /jobs."""

    def __init__(self, client: Bivrotha):
        self._c = client

    def list(self, kind: str | None = None, status: str | None = None, limit: int | None = None,
             cursor: str | None = None, org: str | None = None) -> dict:
        """One page, newest first: {items, total, nextCursor}; pass nextCursor back as cursor."""
        return self._c._send("GET", self._c._mgmt("/jobs", {
            "kind": kind, "status": status, "limit": limit, "cursor": cursor}, org))

    def get(self, id: str, org: str | None = None) -> dict:
        return self._c._send("GET", self._c._mgmt("/jobs/" + urllib.parse.quote(id, safe=""), org=org))

    def cancel(self, id: str, org: str | None = None) -> dict:
        """Cancels a queued or running job; 409 conflict when it has already ended."""
        return self._c._send("POST", self._c._mgmt(f"/jobs/{urllib.parse.quote(id, safe='')}/cancel", org=org))

    def wait(self, id: str, timeout_ms: int = 300_000, interval_ms: int = 2000, org: str | None = None) -> dict:
        """Polls until the job has ended and returns it (succeeded, failed or cancelled: check
        status). Raises BivrothaError code job_wait_timeout (status 0) after timeout_ms; the job keeps running."""
        until = time.monotonic() + timeout_ms / 1000
        while True:
            job = self.get(id, org)
            if job["status"] not in ("queued", "running"):
                return job
            left = until - time.monotonic()
            if left <= 0:
                raise BivrothaError(0, json.dumps({"error": "job_wait_timeout",
                                                   "message": f"job {id} is still {job['status']}"}))
            self._c._sleep(min(interval_ms / 1000, left))
