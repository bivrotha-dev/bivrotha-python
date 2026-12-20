import json
import pathlib
import urllib.parse

import pytest

import bivrotha
from mgmt_ops_gen import OPS

_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
_DOC = json.loads(_FIX.read_text())
CASES = _DOC["management"]["cases"] + _DOC["jobs"]["cases"]


def run(cl, call):
    a, op = cl.aspects, call["op"]
    if op == "aspects.list":
        return a.list(**{k: call.get(k) for k in ("search", "domain", "sensitivity", "limit", "cursor", "type", "origin")})
    if op == "aspects.all":
        return list(a.all(**{k: call.get(k) for k in ("search", "domain", "sensitivity", "limit")}))
    if op == "aspects.get":
        return a.get(call["key"], call.get("depth"), types=call.get("types"), min_weight=call.get("minWeight"))
    if op == "aspects.setOverride":
        return a.set_override(call["key"], call["override"])
    if op == "aspects.clearOverride":
        return a.clear_override(call["key"])
    if op == "paginate":
        q = dict(call["query"])
        out = list(cl.paginate(call["path"], q))
        assert q == call["query"]  # never mutated
        return out
    if op == "billing":
        return cl.billing()
    if op == "tombstone.get":
        return cl.get_tombstone(call["subject"])
    if op == "tombstone.lift":
        return cl.lift_tombstone(call["subject"], call["reason"])
    if op.startswith("jobs."):
        j = cl.jobs
        return {"jobs.list": lambda: j.list(**{k: call.get(k) for k in ("kind", "status", "limit", "cursor")}),
                "jobs.get": lambda: j.get(call["id"]),
                "jobs.cancel": lambda: j.cancel(call["id"]),
                "jobs.wait": lambda: j.wait(call["id"], interval_ms=call.get("intervalMs", 2000))}[op]()
    if op == "vocabulary.install":
        return cl.install_vocabulary(call.get("version", "v1"), call.get("merge", False), pack=call.get("pack"))
    if op == "members.tokens":  # list, then end one token when the case names it
        out = cl.members_tokens(call["userId"], {"orgId": call["orgId"]})
        return cl.members_revoke_token(call["userId"], call["revoke"], {"orgId": call["orgId"]}) if call.get("revoke") else out
    if op == "recommend.bulk.download":
        return cl.recommend_bulk_download(call["id"])
    if op in OPS:
        return OPS[op](cl, call)
    raise AssertionError(f"no Python client method for op {op}")  # fail, never skip


def within(want, got):
    """Every field of want is in got (extra response fields are fine)."""
    if isinstance(want, dict):
        return isinstance(got, dict) and all(within(v, got.get(k)) for k, v in want.items())
    if isinstance(want, list):
        return isinstance(got, list) and len(got) == len(want) and all(within(a, b) for a, b in zip(want, got))
    return want == got


@pytest.mark.parametrize("c", CASES, ids=[c["name"] for c in CASES])
def test_management_conformance(c):
    # OP-12: a case may build the client with the data-space environment, sent next to the org
    admin = {"org": c["call"]["orgId"], "environment": c["call"]["adminEnvironment"]} if "adminEnvironment" in c["call"] else {}
    cl = bivrotha.Bivrotha("http://edge", api_key="k", token_url="http://app/api/oauth/token", sleep=lambda s: None, **admin)
    ex = iter(c["exchanges"])

    def request(req):
        x = next(ex)
        u = urllib.parse.urlsplit(req.full_url)
        assert (req.get_method(), u.netloc, u.path) == (x["request"]["method"], "app", x["request"]["path"])
        assert dict(urllib.parse.parse_qsl(u.query)) == x["request"].get("query", {})
        if "body" in x["request"]:
            assert json.loads(req.data) == x["request"]["body"]
        return x["status"], b"" if x["response"] is None else json.dumps(x["response"]).encode()

    cl._request = request
    if "error" in c:
        with pytest.raises(bivrotha.BivrothaError) as e:
            run(cl, c["call"])
        err = e.value
        assert (err.status, err.code) == (c["error"]["status"], c["error"]["code"])
        if "requiredPlan" in c["error"]:
            assert isinstance(err, bivrotha.PlanUpgradeRequired)
            assert (err.required_plan, err.feature) == (c["error"]["requiredPlan"], c["error"]["feature"])
    else:
        assert within(c["result"], run(cl, c["call"]))
    assert next(ex, None) is None


def test_org_default_and_per_call_override():
    urls = []

    class R:
        status = 200
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"items": [], "nextCursor": null, "replaceId": "r1", "deleted": 0, "upserted": 1}'

    def opener(req, timeout=None):
        urls.append(req.full_url)
        return R()

    cl = bivrotha.Bivrotha("http://edge", api_key="k", token_url="http://app/api/oauth/token",
                           opener=opener, org="o1", sleep=lambda s: None)
    cl.billing()
    cl.aspects.list(search="x", org="o2")
    list(cl.paginate("/audiences", {"limit": 5}))
    cl.catalog_upsert([{"id": str(i)} for i in range(1001)], mode="replace", org="o3")
    assert urls[0] == "http://app/api/v1/billing?orgId=o1"
    assert urls[1] == "http://app/api/v1/aspects?orgId=o2&search=x"
    assert urls[2] == "http://app/api/v1/audiences?orgId=o1&limit=5"
    assert urls[3] == "http://app/api/v1/catalogs/items/replace?orgId=o3"
    assert urls[-1] == "http://app/api/v1/catalogs/items/replace/commit?orgId=o3"
    assert all("orgId=o3" in u for u in urls[3:])


def test_catalog_changes_effects_and_reason():
    seen = []

    class R:
        status = 200
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"items": [], "nextAfter": null, "deleted": 1}'

    def opener(req, timeout=None):
        seen.append((req.get_method(), req.full_url, json.loads(req.data) if req.data else None))
        return R()

    cl = bivrotha.Bivrotha("http://edge", api_key="k", token_url="http://app/api/oauth/token",
                           opener=opener, sleep=lambda s: None)
    cl.catalog_changes()
    cl.catalog_changes(catalog="shop", kind="price_dropped", after=3, limit=50)
    cl.catalog_upsert([{"id": "a"}], effects="all")
    cl.catalog_upsert([{"id": "a"}], effects="profile_only")
    cl.catalog_import("https://f/x", effects="none")
    cl.catalog_delete(["a"], reason="sold")
    assert seen[0][1] == "http://app/api/v1/catalogs/changes"
    assert seen[1][1] == "http://app/api/v1/catalogs/changes?catalog=shop&kind=price_dropped&after=3&limit=50"
    assert "effects" not in seen[2][2] and seen[3][2]["effects"] == "profile_only"
    assert seen[4][2] == {"url": "https://f/x", "effects": "none"}
    assert seen[5][0] == "DELETE" and seen[5][2]["reason"] == "sold"


def test_catalog_offers_and_the_channels_filter():
    seen = []

    class R:
        status = 200
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"{}"

    def opener(req, timeout=None):
        seen.append((req.get_method(), req.full_url, json.loads(req.data) if req.data else None))
        return R()

    cl = bivrotha.Bivrotha("http://edge", api_key="k", token_url="http://app/api/oauth/token",
                           opener=opener, sleep=lambda s: None)
    cl.catalog_offers_get("i1")
    cl.catalog_offers_put("i1", [{"channel": "own-shop", "price": 9.5}], catalog="shop")
    cl.catalog_offers_put("i1", [], catalog="shop")
    cl.catalog_offers_delete("i1", "own-shop", catalog="shop")
    cl.catalog_offers_delete("i1", "own-shop", catalog="shop", external_id="x9")
    cl.catalog_offer_channels()
    cl.recommend(slot="home", filters={"channels": ["own-shop"]})
    assert seen[0][:2] == ("GET", "http://app/api/v1/catalogs/offers?catalog=default&id=i1")
    assert seen[1] == ("PUT", "http://app/api/v1/catalogs/offers",
                       {"catalog": "shop", "id": "i1", "offers": [{"channel": "own-shop", "price": 9.5}]})
    assert seen[2][2]["offers"] == []
    assert seen[3][:2] == ("DELETE", "http://app/api/v1/catalogs/offers?catalog=shop&id=i1&channel=own-shop")
    assert seen[4][1].endswith("&externalId=x9")
    assert seen[5][:2] == ("GET", "http://app/api/v1/catalogs/offers?catalog=default")
    assert seen[6][2]["filters"] == {"channels": ["own-shop"]}


def test_api_version_is_sent_as_a_header_only_when_set():
    seen = []

    class R:
        status = 200
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"{}"

    def opener(req, timeout=None):
        seen.append(req.get_header("Api-version"))
        return R()

    for pin in ("2026-12-19", None):
        cl = bivrotha.Bivrotha("http://edge", api_key="bvk_k", property_id="p", opener=opener,
                               api_version=pin, sleep=lambda s: None)
        cl._send("GET", "/v1/status")
    assert seen == ["2026-12-19", None]


def test_jobs_wait_times_out_with_job_wait_timeout():
    cl = bivrotha.Bivrotha("http://edge", api_key="k", token_url="http://app/api/oauth/token", sleep=lambda s: None)
    cl._request = lambda req: (200, b'{"id": "j1", "status": "running"}')
    with pytest.raises(bivrotha.BivrothaError) as e:
        cl.jobs.wait("j1", timeout_ms=5, interval_ms=1)
    assert (e.value.status, e.value.code) == (0, "job_wait_timeout")
