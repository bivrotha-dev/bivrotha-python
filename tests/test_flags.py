import io
import json
import pathlib

import pytest

from bivrotha import Bivrotha, read_sse
from bivrotha.flags import bucket, evaluate, parse_rfc3339_ms

_HERE = pathlib.Path(__file__).parents[1]
# Mirrors ship testdata/; the monorepo keeps the shared file one level up.
_VEC = _HERE / "testdata" / "flags-v2-vectors.json"
V = json.loads((_VEC if _VEC.exists() else _HERE.parent / "flags-v2-vectors.json").read_text())
FLAGS = {f["key"]: f for f in V["flags"]}


@pytest.mark.parametrize("b", V["bucket"], ids=lambda b: f'{b["salt"]}/{b["flag"]}/{b["subject"]}')
def test_bucket_vectors(b):
    assert f'{bucket(b["salt"], b["flag"], b["subject"]):.12f}' == b["value"]


@pytest.mark.parametrize("c", V["cases"], ids=[c["name"] for c in V["cases"]])
def test_shared_v2_vectors(c):
    assert evaluate(FLAGS[c["flag"]], c["ctx"]) == c["expect"]


def test_rfc3339():
    start = parse_rfc3339_ms("2026-12-17T10:00:00Z")
    assert start == 1_797_501_600_000
    assert parse_rfc3339_ms("2026-12-18T10:00:00.500+01:00") == start + 23 * 3_600_000 + 500
    assert parse_rfc3339_ms("2026-13-01T00:00:00Z") is None


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def test_client_flags_sticky_typed_and_one_exposure():
    calls = []
    doc = {"environment": "prod", "flags": [FLAGS["checkout"], FLAGS["limit"]]}

    def opener(req, timeout):
        calls.append((req.get_method(), req.full_url, req.data))
        return _Resp(json.dumps(doc if req.get_method() == "GET" else {}).encode())

    c = Bivrotha("https://e", api_key="s", property_id="p", opener=opener, flags_mode="poll")
    assert c.flag("checkout", "acct-42") == "control"  # no consent: the fallback, no request
    assert calls == []
    c.set_consent(["analytics", "personalization"])
    v = c.flag("checkout", "acct-42")
    assert v == "b" and all(c.flag("checkout", "acct-42") == v for _ in range(20))
    posts = [x for x in calls if x[0] == "POST"]
    assert len(posts) == 1 and json.loads(posts[0][2])["eventName"] == "$exposure"
    assert len([x for x in calls if x[0] == "GET"]) == 1  # cached ruleset
    assert c.flag_value("limit", "u1", 0) in (10, 20)
    assert c.flag_value("limit", "u1", "x") == "x"  # another type: the fallback
    assert c.flag("missing", "u1", fallback="fb") == "fb"


def test_a_raised_epoch_sends_the_exposure_again_and_the_same_epoch_does_not():
    epoch = {"n": None}
    posts = []

    def opener(req, timeout):
        if req.get_method() == "POST":
            posts.append(req.data)
            return _Resp(b"{}")
        flag = dict(FLAGS["checkout"], **({} if epoch["n"] is None else {"epoch": epoch["n"]}))
        return _Resp(json.dumps({"environment": "prod", "flags": [flag]}).encode())

    c = Bivrotha("https://e", api_key="s", property_id="p", opener=opener, flags_mode="poll")
    c.set_consent(["analytics", "personalization"])
    for _ in range(2):
        c.flag("checkout", "acct-42")
    assert len(posts) == 1
    epoch["n"] = 1
    c.refresh_flags()
    for _ in range(2):
        c.flag("checkout", "acct-42")
    assert len(posts) == 2
    c.refresh_flags()
    for _ in range(2):
        c.flag("checkout", "acct-42")
    assert len(posts) == 2


def test_read_sse_handles_comments_crlf_and_multiline():
    raw = b'retry: 5000\n\n: ping\n\nevent: flags\r\nid: "e2"\r\ndata: {"a":\ndata: 1}\r\n\r\n'
    lines = io.BytesIO(raw).readlines()
    assert list(read_sse(lines)) == [{"event": "flags", "id": '"e2"', "data": '{"a":\n1}'}]


def test_flags_stream_applies_pushed_document():
    import threading

    pushed = {"flags": [{**FLAGS["checkout"], "enabled": False}], "environment": "prod"}
    done = threading.Event()

    def opener(req, timeout):
        if req.full_url.endswith("/v1/flags/stream"):
            if done.is_set():
                raise OSError("closed")
            done.set()
            return _Resp(b"event: flags\nid: e2\ndata: " + json.dumps(pushed).encode() + b"\n\n")
        return _Resp(json.dumps({"environment": "prod", "flags": [FLAGS["checkout"]]}).encode())

    c = Bivrotha("https://e", api_key="s", property_id="p", opener=opener)
    c.set_consent(["personalization"])
    c.flag("checkout", "acct-42")
    assert done.wait(2)
    for _ in range(200):
        if c._etag == "e2":
            break
        done.wait(0.01)
    c.close()
    assert c._etag == "e2" and c._flags[0]["checkout"]["enabled"] is False


def test_client_credentials_use_the_management_token_url():
    urls = []

    def opener(req, timeout):
        urls.append(req.full_url)
        return _Resp(json.dumps({"access_token": "jwt", "expires_in": 3600}).encode())

    c = Bivrotha("https://edge.invalid", client_id="i", client_secret="s", opener=opener)
    assert c.token() == "jwt" and urls == ["https://app.bivrotha.com/api/oauth/token"]
