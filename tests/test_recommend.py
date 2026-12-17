import bivrotha


def test_recommend_sends_the_one_body():
    c = bivrotha.Bivrotha.__new__(bivrotha.Bivrotha)
    sent = []
    c._send = lambda m, p, b=None, i=None: sent.append((m, p, b)) or {}
    c.recommend(catalog="shop", subject="s1", strategy="similar", itemId="a", filters={"inStock": True}, rules=None)
    assert sent == [("POST", "/v1/recommend",
                     {"catalog": "shop", "subject": "s1", "strategy": "similar", "itemId": "a", "filters": {"inStock": True}})]
