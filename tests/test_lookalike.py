import json
import pathlib

import pytest

import bivrotha

_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
_DOC = json.loads(_FIX.read_text())
CASES = _DOC["lookalike"]["cases"] + _DOC["recommend"]["cases"]


@pytest.mark.parametrize("c", CASES, ids=[c["name"] for c in CASES])
def test_edge_conformance(c):
    if "visitorToken" in c:
        pytest.skip("browser/mobile only: server SDKs send no visitor token")
    cl = bivrotha.Bivrotha("http://edge", api_key="k", sleep=lambda s: None)
    sent = []

    def request(req):
        sent.append({"method": req.get_method(), "path": req.full_url[len("http://edge"):],
                     "body": json.loads(req.data)})
        return c.get("status", 200), json.dumps(c.get("response")).encode()

    cl._request = request
    call, opts = c["call"], c["call"].get("options") or {}
    if call["op"] == "lookalike":
        run = lambda: cl.lookalike(call.get("context"), **opts)  # noqa: E731
    elif call["op"] == "recommend":
        run = lambda: cl.recommend(**call["body"])  # noqa: E731
    else:
        run = lambda: cl.lookalike_score(call["seed"], **opts)  # noqa: E731
    if c.get("error") is True:
        with pytest.raises(ValueError):
            run()
        assert sent == []
        return
    if c.get("error"):
        with pytest.raises(bivrotha.BivrothaError) as e:
            run()
        assert (e.value.status, e.value.code) == (c["error"]["status"], c["error"]["code"])
    else:
        assert run() == c["result"]
    assert sent == [c["request"]]
