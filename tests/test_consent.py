import json
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from bivrotha import Bivrotha, BivrothaError

_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
_DOC = json.loads(_FIX.read_text())


def edge(responses):
    """Replies with `responses` in order ({status, headers?, body}); records (method, raw path, body)."""
    seen, queue = [], list(responses)

    class H(BaseHTTPRequestHandler):
        def handle_one(self):
            n = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(n)
            seen.append({"method": self.command, "path": self.path, **({"body": json.loads(raw)} if raw else {})})
            r = queue.pop(0) if queue else {"status": 200, "body": {}}
            self.send_response(r["status"])
            for k, v in (r.get("headers") or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(json.dumps(r["body"]).encode())

        do_GET = do_POST = do_PUT = handle_one

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def client(srv):
    return Bivrotha(f"http://127.0.0.1:{srv.server_port}", api_key="k", sleep=lambda s: None)


@pytest.mark.parametrize("c", _DOC["consentErrors"]["cases"], ids=lambda c: c["name"])
def test_consent_errors(c):
    srv, seen = edge(c["responses"])
    try:
        with pytest.raises(BivrothaError) as e:
            client(srv).revoke(c["call"]["subject"], erase=c["call"]["erase"])
    finally:
        srv.shutdown()
    want = c["error"]
    assert e.value.status == want["status"] and e.value.code == want["code"]
    if "message" in want:
        assert e.value.message == want["message"]
    if "retryAfter" in want:
        assert e.value.retry_after == want["retryAfter"]
    assert len(seen) == c["requests"]
    assert seen[0] == c["request"]


@pytest.mark.parametrize("c", _DOC["consentGet"]["cases"], ids=lambda c: c["name"])
def test_consent_get(c):
    srv, seen = edge([{"status": c["status"], "body": c["response"]}])
    try:
        got = client(srv).consent_get(c["call"]["subject"])
    finally:
        srv.shutdown()
    assert got == c["result"]
    assert seen == [c["request"]]
