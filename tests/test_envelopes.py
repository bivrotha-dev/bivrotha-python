import json
import pathlib

import pytest

from bivrotha import BivrothaError
from bivrotha.envelopes import send_envelopes
from bivrotha.webhooks import SIGNATURE_HEADER, verify_webhook

# The one SDK conformance file (MOB-5): sdk/conformance.json upstream, testdata/ in the mirror.
_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
CASES = json.loads(_FIX.read_text())["signedEnvelopeBatch"]["cases"]


def env(i):
    return {"id": i, "type": "acme.form.submitted", "occurred_at": "2026-12-19T10:00:00Z", "person": {"id": "acc_1"}}


def fake_post(status, answer, seen=None):
    def post(url, headers, body):
        if seen is not None:
            seen.append((url, headers, body))
        return status, json.dumps(answer)
    return post


def test_signs_the_raw_body_and_returns_the_per_item_results_of_a_batch():
    seen = []
    answer = {"accepted": 1, "results": [{"id": "a", "status": "accepted", "events": 1},
                                         {"id": "b", "status": "ignored", "events": 0}]}
    r = send_envelopes("https://e/v1/connectors/envelope?source=s", "whsec", [env("a"), env("b")],
                       post=fake_post(202, answer, seen), now=1766138400)
    assert [x["status"] for x in r] == ["accepted", "ignored"]
    url, headers, body = seen[0]
    assert len(json.loads(body)) == 2
    assert verify_webhook("whsec", body, headers[SIGNATURE_HEADER], now=1766138400)


def test_one_envelope_is_posted_as_an_object():
    seen = []
    send_envelopes("u", "s", [env("a")], post=fake_post(202, {"accepted": 1}, seen))
    assert json.loads(seen[0][2])["id"] == "a"


def test_refuses_an_empty_or_oversized_batch_without_a_request():
    seen = []
    for batch in ([], [env(str(i)) for i in range(101)]):
        with pytest.raises(BivrothaError) as e:
            send_envelopes("u", "s", batch, post=fake_post(202, {}, seen))
        assert e.value.code == "too_many"
    assert seen == []


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_signed_envelope_batch_conformance(case):
    seen = []
    sent = [env(f"e{i + 1}") for i in range(case["envelopes"])]
    run = lambda: send_envelopes("u", "s", sent, post=fake_post(case.get("status", 202), case.get("answer", {}), seen))  # noqa: E731
    if case.get("error"):
        with pytest.raises(BivrothaError) as e:
            run()
        assert e.value.code == case["error"]
    else:
        assert run() == case["returns"]
    if case.get("request", 0) is None:
        assert seen == []
