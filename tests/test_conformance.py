import json
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from bivrotha import Bivrotha, BivrothaError

CASES = json.loads((pathlib.Path(__file__).parents[1] / "conformance.json").read_text())["cases"]


def fake_edge(responses):
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("content-length") or 0)
            seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, json.loads(self.rfile.read(n) or b"null")))
            code = responses[len(seen) - 1]
            self.send_response(code)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def subset(want, got):
    if isinstance(want, dict):
        return all(k in got and subset(v, got[k]) for k, v in want.items())
    return want == got


@pytest.mark.parametrize("c", CASES, ids=[c["name"] for c in CASES])
def test_conformance(c):
    srv, seen = fake_edge(c["responses"])
    try:
        cl = Bivrotha(f"http://127.0.0.1:{srv.server_port}", api_key="k", sleep=lambda s: None)
        if c["consent"] is not None:
            cl.set_consent(c["consent"])
        err = None
        for call in c["calls"]:
            try:
                if call["op"] == "track":
                    cl.track(call["event"], call["props"], call["subject"], call["purpose"])
                elif call["op"] == "batch":
                    cl.batch(call["events"])
                else:
                    cl.identify(call.get("accountId"), contact=call.get("contact"))
            except BivrothaError as e:
                err = e
        assert len(seen) == c["requests"]
        if "errorStatus" in c:
            assert err and err.status == c["errorStatus"]
        if c.get("sameIdempotencyKey"):
            keys = {h["idempotency-key"] for _, h, _ in seen}
            assert len(keys) == 1
        if "path" in c:
            assert seen[0][0] == c["path"]
            assert seen[0][1]["authorization"] == "Bearer k"
        if "body" in c:
            assert subset(c["body"], seen[0][2])
        if "batchEvents" in c:
            assert [e["event"] for e in seen[0][2]["events"]] == c["batchEvents"]
    finally:
        srv.shutdown()
