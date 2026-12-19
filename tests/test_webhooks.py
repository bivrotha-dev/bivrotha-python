import hashlib
import hmac
import json
import pathlib

import pytest

from bivrotha import BivrothaError
from bivrotha.webhooks import (SAMPLE_WEBHOOKS, WEBHOOK_SUCCESSORS, WEBHOOK_TYPES, construct_event,
                               sign_webhook, verify_webhook)

# The one SDK conformance file: sdk/conformance.json upstream, testdata/ in the mirror.
_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
CASES = json.loads(_FIX.read_text())["webhooks"]["cases"]


def _signature(c):
    t = c["now"] + c.get("skew", 0)
    how = c["signature"]
    if how == "none":
        return None
    if how == "sha256":
        return "sha256=" + hmac.new(c["secret"].encode(), c["body"].encode(), hashlib.sha256).hexdigest()
    return sign_webhook("another secret" if how == "bad" else c["secret"], c["body"], t)


@pytest.mark.parametrize("c", CASES, ids=[c["name"] for c in CASES])
def test_conformance(c):
    sig = _signature(c)
    body = c["body"]
    if c.get("tamper"):
        body = body[:-2] + ("x" if body[-2] != "x" else "y") + body[-1]
    if c.get("bare"):
        arg, kw = sig, {"event": c.get("event")}
    else:
        arg, kw = {**c["headers"], **({"x-bivrotha-signature": sig} if sig else {})}, {}
    want = c["expect"]
    if "error" in want:
        with pytest.raises(BivrothaError) as e:
            construct_event(c["secret"], body, arg, now=c["now"], strict=c.get("strict", False), **kw)
        assert e.value.code == want["error"] and not e.value.retryable
        return
    got = construct_event(c["secret"], body, arg, now=c["now"], strict=c.get("strict", False), **kw)
    assert (got["type"], got["family"], got["delivery_id"]) == (want["type"], want["family"], want["deliveryId"])
    assert got["data"] == json.loads(c["body"])


def test_verify_webhook_window_and_rotation():
    sig = sign_webhook("s", "{}", 1000)
    assert verify_webhook("s", "{}", sig, now=1000)
    assert verify_webhook("s", b"{}", sig, now=1300)
    assert not verify_webhook("s", "{}", sig, now=1301)
    assert not verify_webhook("other", "{}", sig, now=1000)
    assert not verify_webhook("s", "{}", None, now=1000)
    assert not verify_webhook("s", "{}", "v1=abc", now=1000)
    # during a secret rotation the header carries one v1 per secret
    both = sig + "," + sign_webhook("new", "{}", 1000).split(",")[1]
    assert verify_webhook("new", "{}", both, now=1000) and verify_webhook("s", "{}", both, now=1000)


def test_generated_catalog():
    assert len(WEBHOOK_TYPES) >= 17 and set(WEBHOOK_TYPES) == set(SAMPLE_WEBHOOKS)
    assert WEBHOOK_TYPES["key.rotate"] == "management" and WEBHOOK_TYPES["audience_entered"] == "data"
    assert WEBHOOK_SUCCESSORS["segment_entered"] == "audience_entered"
    assert "profile_id" in SAMPLE_WEBHOOKS["audience_entered"]
    # a sample, signed, comes back as the typed event
    body = json.dumps(SAMPLE_WEBHOOKS["key.rotate"])
    got = construct_event("s", body, sign_webhook("s", body, 50), now=50)
    assert got["type"] == "key.rotate" and got["delivery_id"] == SAMPLE_WEBHOOKS["key.rotate"]["id"]
