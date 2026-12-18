import bivrotha


def test_receipt_warnings_are_kept_and_logged(caplog):
    c = bivrotha.Bivrotha.__new__(bivrotha.Bivrotha)
    c._outbox = None
    c._allowed = lambda p: True
    w = {"eventId": "e1", "path": "purposes", "rule": "no_stored_consent"}
    c._send = lambda m, p, b=None, i=None: {"accepted": 1, "warnings": [w]}
    with caplog.at_level("WARNING", logger="bivrotha"):
        assert c.track("item_viewed", {"item_id": "i1"}, {"accountId": "a1"})
    assert c.warnings == [w]
    assert "no_stored_consent" in caplog.text
    c._send = lambda m, p, b=None, i=None: {"accepted": 1}
    c.track("item_viewed", {"item_id": "i1"}, {"accountId": "a1"})
    assert c.warnings == []
