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
