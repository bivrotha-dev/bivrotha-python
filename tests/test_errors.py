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


def test_quota_exceeded_is_never_retried_but_rate_limited_is():
    import json
    import urllib.error
    import io
    import bivrotha

    quota = {"error": "quota_exceeded", "meter": "accepted_events", "scope": "plan", "limit": 100000,
             "used": 100000, "resetsAt": "2027-01-01T00:00:00Z", "upgradeUrl": "https://app.bivrotha.com/billing"}
    answers = [(429, quota, {"retry-after": "1080000"}), (429, {"error": "rate_limited", "retryable": True}, {}),
               (200, {}, {})]
    calls = []

    def opener(req, timeout=None):
        calls.append(req.full_url)
        status, body, headers = answers[len(calls) - 1] if len(calls) <= len(answers) else (200, {}, {})
        if status == 200:
            class R:
                status = 200
                headers = {}
                def read(self): return b"{}"
                def __enter__(self): return self
                def __exit__(self, *a): return False
            return R()
        raise urllib.error.HTTPError(req.full_url, status, "x", headers, io.BytesIO(json.dumps(body).encode()))

    c = bivrotha.Bivrotha(base_url="https://x.test", api_key="k", property_id="p", opener=opener, sleep=lambda s: None)
    try:
        c.lookalike_score("best_customers")
        raise AssertionError("expected QuotaExceeded")
    except bivrotha.QuotaExceeded as e:
        assert isinstance(e, bivrotha.BivrothaError) and not e.retryable and e.retry_after == 1080000
        assert (e.meter, e.scope, e.limit, e.used) == ("accepted_events", "plan", 100000, 100000)
        assert (e.resets_at, e.upgrade_url) == ("2027-01-01T00:00:00Z", "https://app.bivrotha.com/billing")
    assert len(calls) == 1
    c.lookalike_score("best_customers")  # rate_limited then 200: retried
    assert len(calls) == 3
    # an older server's body without retryable:false
    assert not bivrotha.QuotaExceeded(429, '{"error":"quota_exceeded"}').retryable
