import bivrotha


def _client(doc):
    c = bivrotha.Bivrotha.__new__(bivrotha.Bivrotha)
    sent = []

    def send(m, p, b=None, i=None):
        sent.append((m, p, b))
        return doc if m == "GET" else {}

    c._send = send
    c._allowed = lambda p: True
    return c, sent


def test_not_interested_merges_without_duplicates():
    c, sent = _client({"preferences": {"not_interested": {"value": ["a", "b"]}}})
    assert c.not_interested("u 1", ["b", "c", ""])
    assert sent[-1] == ("PUT", "/v1/profiles/u%201/preferences",
                        {"values": {"not_interested": ["a", "b", "c"]}})


def test_hide_brand_empty_is_noop():
    c, sent = _client({})
    assert not c.hide_brand("u", [])
    assert sent == []


def test_changes_query():
    c, sent = _client({"changes": [], "next": ""})
    c.changes(after="5", limit=10)
    assert sent == [("GET", "/v1/profiles/changes?after=5&limit=10", None)]
