from bivrotha import BivrothaError


def test_parses_api_error_shape():
    e = BivrothaError(400, '{"error":"invalid_request","message":"bad","fields":[{"path":"x","rule":"r"}],'
                           '"requestId":"rq","docs":"https://d"}')
    assert (e.code, e.message, e.request_id, e.docs) == ("invalid_request", "bad", "rq", "https://d")
    assert e.fields == [{"path": "x", "rule": "r"}] and not e.retryable


def test_non_json_body_is_the_message():
    e = BivrothaError(503, "upstream down")
    assert (e.code, e.message, e.retryable) == ("http_503", "upstream down", True)
