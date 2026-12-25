import io

from bivrotha import read_sse


def test_read_sse_handles_comments_crlf_and_multiline():
    raw = b'retry: 5000\n\n: ping\n\nevent: flags\r\nid: "e2"\r\ndata: {"a":\ndata: 1}\r\n\r\n'
    lines = io.BytesIO(raw).readlines()
    assert list(read_sse(lines)) == [{"event": "flags", "id": '"e2"', "data": '{"a":\n1}'}]
