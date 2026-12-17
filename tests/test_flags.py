import io
import json
import pathlib

import pytest

from bivrotha import Bivrotha
from bivrotha.flags import bucket, evaluate, parse_rfc3339_ms

V = json.loads((pathlib.Path(__file__).parents[2] / "flags-v2-vectors.json").read_text())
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

    c = Bivrotha("https://e", api_key="s", property_id="p", opener=opener)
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
