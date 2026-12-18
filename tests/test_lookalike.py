import json
import pathlib

import pytest

import bivrotha

_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
CASES = json.loads(_FIX.read_text())["lookalike"]["cases"]


@pytest.mark.parametrize("c", CASES, ids=[c["name"] for c in CASES])
def test_lookalike_conformance(c):
    cl = bivrotha.Bivrotha.__new__(bivrotha.Bivrotha)
    sent = []
    cl._send = lambda m, p, b=None, i=None: sent.append({"method": m, "path": p, "body": b}) or c.get("response")
    call, opts = c["call"], c["call"].get("options") or {}
    if call["op"] == "lookalike":
        run = lambda: cl.lookalike(call.get("context"), **opts)  # noqa: E731
    else:
        run = lambda: cl.lookalike_score(call["seed"], **opts)  # noqa: E731
    if c.get("error"):
        with pytest.raises(ValueError):
            run()
        assert sent == []
        return
    assert run() == c["result"]
    assert sent == [c["request"]]
