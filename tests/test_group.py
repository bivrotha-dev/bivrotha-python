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


def test_group_proposals_routes():
    sent = []
    c = _client(sent)
    c.list_group_proposals()
    c.list_group_proposals(kind="household", status="all", limit=5)
    c.decide_group_proposal("p/1", "accept", group_id="hh1", actor="me")
    c.decide_group_proposal("p1", "dismiss")
    assert sent == [("GET", "/v1/groups/proposals", None),
                    ("GET", "/v1/groups/proposals?kind=household&status=all&limit=5", None),
                    ("POST", "/v1/groups/proposals/p%2F1?actor=me", {"action": "accept", "groupId": "hh1"}),
                    ("POST", "/v1/groups/proposals/p1", {"action": "dismiss"})]
