import asyncio
import json
import pathlib

import pytest

from bivrotha import Bivrotha
from bivrotha.context import from_context, with_subject
from bivrotha.identifiers import hash_identifier, normalize_email, normalize_phone, scrub_pii

_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
_CASES = json.loads(_FIX.read_text())["identifierHelpers"]["cases"]


@pytest.mark.parametrize("c", _CASES, ids=[c["name"] for c in _CASES])
def test_identifier_conformance(c):
    fn = c["fn"]
    if fn == "normalizeEmail":
        got = normalize_email(c["input"])
    elif fn == "normalizePhone":
        got = normalize_phone(c["input"], c.get("defaultCallingCode"))
    elif fn == "hashIdentifier":
        got = hash_identifier(c["kind"], c["input"], c.get("defaultCallingCode"))
    else:
        got = scrub_pii(c["input"], c.get("allow", ()), c.get("deny", ()))
    assert got == c["expect"]


def test_scrub_pii_copies():
    i = {"password": "x", "a": ["b@c.de"]}
    scrub_pii(i)
    assert i == {"password": "x", "a": ["b@c.de"]}


class _Probe:
    """Records what track() gets; stands in for a client."""
    def __init__(self):
        self.calls = []
    def track(self, event, props=None, subject=None, purpose="analytics", **kw):
        self.calls.append((event, subject, purpose))
        return True


def test_context_binds_and_unbinds():
    c = Bivrotha.__new__(Bivrotha)
    assert from_context() is None
    with with_subject(c, {"anonymous_id": "a1"}, consent=["analytics"]) as b:
        assert from_context() is b
    assert from_context() is None


def test_context_follows_asyncio_tasks_apart():
    probe = _Probe()

    async def handler(aid):
        with with_subject(probe, {"anonymous_id": aid}):
            await asyncio.sleep(0.01)
            from_context().track("seen")

    async def main():
        await asyncio.gather(handler("a1"), handler("a2"))

    asyncio.run(main())
    assert sorted(s["anonymous_id"] for _, s, _ in probe.calls) == ["a1", "a2"]
