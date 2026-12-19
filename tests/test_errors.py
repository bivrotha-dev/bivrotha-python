from bivrotha import BivrothaError


def test_parses_api_error_shape():
    e = BivrothaError(400, '{"error":"invalid_request","message":"bad","fields":[{"path":"x","rule":"r"}],'
                           '"requestId":"rq","docs":"https://d"}')
    assert (e.code, e.message, e.request_id, e.docs) == ("invalid_request", "bad", "rq", "https://d")
    assert e.fields == [{"path": "x", "rule": "r"}] and not e.retryable


def test_non_json_body_is_the_message():
    e = BivrothaError(503, "upstream down")
    assert (e.code, e.message, e.retryable) == ("http_503", "upstream down", True)


def test_sends_sdk_user_agent():
    import bivrotha
    seen = {}

    class R:
        status = 200
        headers = {}
        def read(self): return b"{}"
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def opener(req, timeout=None):
        seen["ua"] = req.get_header("User-agent")
        return R()

    c = bivrotha.Bivrotha(base_url="https://x.test", api_key="k", property_id="p", opener=opener)
    c.lookalike_score("best_customers", context={"country": "US"})
    assert seen["ua"] == f"bivrotha-python/{bivrotha.SDK_VERSION}"


def test_retryable_and_retry_after_come_from_the_body():
    e = BivrothaError(429, '{"error":"rate_limited","retryable":true,"retryAfter":12}')
    assert e.retryable and e.retry_after == 12
    # the body beats the status table, both ways
    assert not BivrothaError(503, '{"error":"profile_unavailable","retryable":false}').retryable
    assert BivrothaError(400, '{"error":"x","retryable":true}').retryable
    # an older body: the status decides, and there is no wait
    old = BivrothaError(502, '{"error":"upstream_error"}')
    assert old.retryable and old.retry_after is None
    assert BivrothaError(429, '{"error":"rate_limited","retryAfter":0}').retry_after is None


def test_a_retry_loop_follows_retryable_and_waits_retry_after():
    import bivrotha
    answers = [
        (429, b'{"error":"rate_limited","retryable":true,"retryAfter":7}'),
        (500, b'{"error":"internal","retryable":false}'),
    ]
    slept = []
    c = bivrotha.Bivrotha(base_url="https://x.test", api_key="k", property_id="p")
    c._request = lambda req: answers.pop(0)
    c._sleep = slept.append
    try:
        c.profile("u")
    except BivrothaError as e:
        assert e.status == 500 and e.code == "internal"
    else:
        raise AssertionError("a 500 that says retryable false is not retried")
    assert len(slept) == 1 and slept[0] >= 7 and not answers
