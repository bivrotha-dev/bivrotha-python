import json
import pathlib
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from bivrotha import BatchResult, Bivrotha, BivrothaError, event_id_from, valid_traceparent

_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
DOC = json.loads(_FIX.read_text())
TP = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


def edge(replies):
    """A fake edge answering each request with the next (status, body); `seen` keeps method, path, query, body."""
    seen = []
    it = iter(replies)

    class H(BaseHTTPRequestHandler):
        def handle_any(self):
            from urllib.parse import parse_qsl, urlsplit
            u = urlsplit(self.path)
            n = int(self.headers.get("content-length") or 0)
            seen.append({"method": self.command, "path": u.path, "query": dict(parse_qsl(u.query)),
                         "body": json.loads(self.rfile.read(n)) if n else None})
            status, body = next(it, (200, {}))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        do_POST = do_GET = handle_any

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def client(srv, consent=("analytics",)):
    c = Bivrotha(f"http://127.0.0.1:{srv.server_port}", api_key="k", sleep=lambda s: None)
    c.set_consent(list(consent))
    return c


EVENT_IDS = DOC["eventIdFrom"]["cases"]


@pytest.mark.parametrize("c", EVENT_IDS, ids=[c["name"] for c in EVENT_IDS])
def test_event_id_from_conformance(c):
    assert event_id_from(c["namespace"], *c["parts"]) == c["expected"]


def test_event_id_from_rejects_bad_input():
    with pytest.raises(TypeError):
        event_id_from("")
    with pytest.raises(TypeError):
        event_id_from("orders", 1)


TRACE = [c for c in DOC["trace"]["cases"] if "py" in c.get("sdks", ["py"])]


@pytest.mark.parametrize("c", TRACE, ids=[c["name"] for c in TRACE])
def test_trace_conformance(c):
    srv, seen = edge([])
    try:
        cl = client(srv)
        if "requestHeader" in c:
            cl = cl.for_request(c["requestHeader"])
        cl.track("view", {}, {"accountId": "u1"}, traceparent=c["traceparent"])
        assert seen[0]["body"].get("traceparent") == c["expect"]["traceparent"]
        assert seen[0]["body"]["eventName"] == "view"  # an invalid value never drops the event
    finally:
        srv.shutdown()


def test_valid_traceparent():
    assert valid_traceparent(TP) == TP
    assert valid_traceparent(None) is None
    assert valid_traceparent(TP + "\n") is None
    assert valid_traceparent(TP.replace("00-", "ff-", 1)) is None


def test_batch_item_traceparent_wins_over_request_and_junk_is_dropped():
    srv, seen = edge([])
    try:
        cl = client(srv).for_request(TP)
        other = "00-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-bbbbbbbbbbbbbbbb-00"
        cl.batch([{"event": "a", "traceparent": other}, {"event": "b"}])
        assert [e.get("traceparent") for e in seen[0]["body"]["events"]] == [other, TP]
        client(srv).batch([{"event": "c", "traceparent": "junk"}])
        assert "traceparent" not in seen[1]["body"]["events"][0]
    finally:
        srv.shutdown()


def test_batch_defaults_atomic_and_receipt():
    receipt = {"accepted": 0, "duplicate": 2, "replayed": True, "payloadMismatches": 1,
               "events": [{"index": 0, "status": "duplicate", "payloadMatches": False,
                           "duplicateOf": "e1", "firstReceivedAt": "2025-01-01T00:00:00Z"}]}
    srv, seen = edge([(202, receipt), (202, {"accepted": 1})])
    try:
        cl = client(srv)
        d = {"consentRef": "cr_1", "sentAt": "2025-01-01T00:00:00Z"}
        r = cl.batch([{"event": "a"}, {"event": "b"}], defaults=d, atomic=True)
        assert isinstance(r, BatchResult) and r == 2
        assert r.replayed is True and r.payload_mismatches == 1
        assert r.events[0]["duplicateOf"] == "e1" and r.events[0]["payloadMatches"] is False
        assert seen[0]["body"]["defaults"] == d and seen[0]["query"] == {"atomic": "1"}
        r = cl.batch([{"event": "a"}])
        assert (r, r.replayed, r.payload_mismatches) == (1, False, 0)
        assert "defaults" not in seen[1]["body"] and seen[1]["query"] == {}
        assert cl.batch([{"event": "a", "purpose": "advertising"}]) == 0  # nothing sent, nothing waits
    finally:
        srv.shutdown()


ALIAS = DOC["alias"]["cases"]


@pytest.mark.parametrize("c", ALIAS, ids=[c["name"] for c in ALIAS])
def test_alias_conformance(c):
    srv, seen = edge([(x["status"], x["response"]) for x in c["exchanges"]])
    try:
        cl = client(srv, c["consent"])
        call = c["call"]
        try:
            if call["op"] == "alias":
                got = cl.alias(call["anonymousId"], call["accountId"])
            else:
                got = cl.alias_batch(call["pairs"], dry_run=call.get("dryRun", False))
        except BivrothaError as e:
            assert (e.status, e.code) == (c["error"]["status"], c["error"]["code"])
        else:
            assert "error" not in c and got == c["result"]
        assert [{k: s[k] for k in ("method", "path", "query", "body")} for s in seen] == \
            [{**x["request"], "body": x["request"].get("body")} for x in c["exchanges"]]
    finally:
        srv.shutdown()


def test_alias_batch_chunks_and_numbers_rows_over_the_whole_list():
    row = lambda i: {"index": i, "status": "linked"}
    srv, seen = edge([(200, {"results": [row(i) for i in range(1000)], "counts": {"linked": 1000}}),
                      (200, {"results": [row(0)], "counts": {"linked": 1}})])
    try:
        pairs = [{"anonymousId": f"s{i}", "accountId": "u"} for i in range(1001)]
        pairs[1000]["observedAt"] = datetime(2025, 3, 1, 10, tzinfo=timezone.utc)
        r = client(srv, ["personalization"]).alias_batch(pairs)
        assert [len(s["body"]["pairs"]) for s in seen] == [1000, 1]
        assert seen[1]["body"]["pairs"][0]["observedAt"] == "2025-03-01T10:00:00+00:00"
        assert r["results"][1000]["index"] == 1000 and r["counts"]["linked"] == 1001 and r["dryRun"] is False
    finally:
        srv.shutdown()
