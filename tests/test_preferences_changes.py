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


def test_hide_owner_and_follow_merge_lists():
    c, sent = _client({"preferences": {"followed_owners": {"value": ["a"]}}})
    assert c.hide_owner("u", "s1")
    assert sent[-1] == ("PUT", "/v1/profiles/u/preferences", {"values": {"hidden_owners": ["s1"]}})
    assert c.follow("u", "owner", ["a", "b"])
    assert sent[-1][2] == {"values": {"followed_owners": ["a", "b"]}}


def test_unfollow_removes_and_clears_an_empty_list():
    c, sent = _client({"preferences": {"followed_brands": {"value": ["x", "y"]}}})
    assert c.unfollow("u", "brand", "x")
    assert sent[-1][2] == {"values": {"followed_brands": ["y"]}}
    assert c.unfollow("u", "brand", ["x", "y"])
    assert sent[-1][2] == {"values": {"followed_brands": None}}


def test_follow_rejects_an_unknown_kind():
    c, _ = _client({})
    try:
        c.follow("u", "seller", "a")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_set_sizes_sends_entries_without_unset_keys():
    c, sent = _client({})
    sizes = [
        {"domain": "shoes", "value": "10.5", "system": "us", "scale": "mens"},
        {"domain": "tops", "value": "M"},
    ]
    assert c.set_sizes("u", sizes)
    assert sent[-1] == ("PUT", "/v1/profiles/u/preferences", {"values": {"sizes": sizes}})
