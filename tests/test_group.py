import bivrotha


def _client(sent):
    c = bivrotha.Bivrotha.__new__(bivrotha.Bivrotha)
    c._send = lambda m, p, b=None, i=None: sent.append((m, p, b)) or {}
    return c


def test_set_group_sends_only_given_fields():
    sent = []
    _client(sent).set_group("acme co", traits={"plan": "pro"}, add_members=[{"subject": "u1"}])
    assert sent == [("PUT", "/v1/groups/acme%20co",
                     {"traits": {"plan": "pro"}, "addMembers": [{"subject": "u1"}]})]


def test_get_group_query():
    sent = []
    c = _client(sent)
    c.get_group("g1")
    c.get_group("g1", purpose="analytics", limit=50)
    assert sent == [("GET", "/v1/groups/g1", None),
                    ("GET", "/v1/groups/g1?purpose=analytics&limit=50", None)]
