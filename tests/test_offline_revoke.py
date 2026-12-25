import io
import json
import urllib.error

from bivrotha import Bivrotha


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def test_revoke_posts_wire_purposes_and_erase():
    sent = []

    def opener(req, timeout):
        sent.append((req.full_url, json.loads(req.data)))
        return _Resp(b'{"revoked":["collection_stopped"]}')

    c = Bivrotha("https://e", api_key="s", opener=opener)
    assert c.revoke("u1", ["analytics"], erase=True) == {"revoked": ["collection_stopped"]}
    assert sent == [("https://e/v1/consent/revoke",
                     {"subject": "u1", "purposes": ["PURPOSE_ANALYTICS"], "erase": True})]


def test_offline_outbox_keeps_and_replays_in_order(tmp_path):
    up = {"on": False}
    got = []

    def opener(req, timeout):
        if not up["on"]:
            raise urllib.error.URLError("down")
        got.append(req.headers.get("Idempotency-key"))
        return _Resp(b"{}")

    c = Bivrotha("https://e", api_key="s", opener=opener, offline_dir=str(tmp_path),
                 max_retries=0, sleep=lambda s: None)
    c.set_consent(["analytics"])
    assert c.track("a") and c.track("b")
    assert len((tmp_path / "bivrotha-outbox.jsonl").read_text().splitlines()) == 2
    up["on"] = True
    c.track("c")  # a success replays the outbox
    assert len(got) == 3 and c.flush_offline() == 0


def test_client_credentials_use_the_management_token_url():
    urls = []

    def opener(req, timeout):
        urls.append(req.full_url)
        return _Resp(json.dumps({"access_token": "jwt", "expires_in": 3600}).encode())

    c = Bivrotha("https://edge.invalid", client_id="i", client_secret="s", opener=opener)
    assert c.token() == "jwt" and urls == ["https://app.bivrotha.com/api/oauth/token"]
