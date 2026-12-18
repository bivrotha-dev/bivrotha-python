import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from bivrotha import Bivrotha, BivrothaError

# The one SDK conformance file (MOB-5): sdk/conformance.json upstream, testdata/ in the mirror.
_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
CASES = json.loads(_FIX.read_text())["server"]["cases"]


LIVE = {k: os.environ.get(f"BV_{k}") for k in ("EDGE_URL", "PROPERTY_ID", "PROPERTY_SECRET")}
MODES = ["fake"] + (["live"] if all(LIVE.values()) else [])
V7 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def fake_edge(responses, upstream=None):
    """Replies with scripted codes, or (live) forwards to the real edge and relays its answer."""
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("content-length") or 0)
            seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, json.loads(self.rfile.read(n) or b"null")))
            body = b"{}"
            code = 0 if upstream else responses[len(seen) - 1]
            if upstream:
                h = {k: v for k, v in seen[-1][1].items() if k in ("content-type", "x-bivrotha-property", "x-bivrotha-secret", "idempotency-key")}
                try:
                    with urllib.request.urlopen(urllib.request.Request(upstream + self.path, data=json.dumps(seen[-1][2]).encode(), headers=h)) as r:
                        code, body = r.status, r.read()
                except urllib.error.HTTPError as e:
                    code, body = e.code, e.read()
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def subset(want, got):
    if isinstance(want, dict):
        return all(k in got and subset(v, got[k]) for k, v in want.items())
    return want == got


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("c", CASES, ids=[c["name"] for c in CASES])
def test_conformance(c, mode):
    live = mode == "live"
    if live and not c.get("live"):
        pytest.skip("scripted failure case")
    srv, seen = fake_edge(c["responses"], LIVE["EDGE_URL"] if live else None)
    try:
        cl = Bivrotha(f"http://127.0.0.1:{srv.server_port}", api_key=LIVE["PROPERTY_SECRET"] if live else "k",
                      property_id=LIVE["PROPERTY_ID"] if live else None, sleep=lambda s: None)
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
        if "errorStatus" not in c:
            assert err is None, err
        if "path" in c:
            assert seen[0][0] == c["path"]
            assert live or seen[0][1]["authorization"] == "Bearer k"
        if c.get("uuidv7"):
            assert V7.match(seen[0][2]["eventId"])
        if "body" in c:
            assert subset(c["body"], seen[0][2])
        if "batchEvents" in c:
            assert [e["eventName"] for e in seen[0][2]["events"]] == c["batchEvents"]
    finally:
        srv.shutdown()


def test_generated_envelope_in_sync():
    if not (pathlib.Path(__file__).parents[3] / "proto").is_dir():
        pytest.skip("needs the monorepo's proto/ (standalone mirror)")
    gen = pathlib.Path(__file__).parents[1] / "gen_envelope.mjs"
    r = subprocess.run(["node", str(gen), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
