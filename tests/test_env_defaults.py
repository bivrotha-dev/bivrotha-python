from bivrotha import DEFAULT_EDGE_URL, Bivrotha, env_default

NAMES = ["API_KEY", "PROPERTY_ID", "EDGE_URL", "API_URL", "TOKEN", "ORG", "API_TOKEN"]


def _clear(monkeypatch):
    for p in ("BIVROTHA_", "NET_"):
        for n in NAMES:
            monkeypatch.delenv(p + n, raising=False)


def test_new_names_win_over_net(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("NET_ORG", "old")
    assert env_default("ORG") == "old"
    monkeypatch.setenv("BIVROTHA_ORG", "new")
    assert env_default("ORG") == "new"
    monkeypatch.setenv("NET_API_TOKEN", "legacy")
    assert env_default("TOKEN") == "legacy"


def test_client_reads_shared_variables(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("BIVROTHA_API_KEY", "bvk_env")
    monkeypatch.setenv("BIVROTHA_PROPERTY_ID", "p_env")
    c = Bivrotha()
    assert c._key == "bvk_env" and c._property == "p_env" and c._base == DEFAULT_EDGE_URL
    monkeypatch.setenv("BIVROTHA_EDGE_URL", "https://edge.env/")
    assert Bivrotha(api_key="bvk_x")._base == "https://edge.env"


def test_api_key_prefix_warns_once(monkeypatch, caplog):
    _clear(monkeypatch)
    with caplog.at_level("WARNING", logger="bivrotha"):
        Bivrotha(api_key="bvk_x")
        assert not caplog.records
        Bivrotha(api_key="bvp_x")
    assert [r.getMessage() for r in caplog.records] == ["api_key: expected a bvk_ secret key"]
