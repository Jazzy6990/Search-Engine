"""Tests for the search service. Run from the backend folder with:  pytest"""
import pytest

from services import search_service as svc


def do_search(q="", category=None, min_price=None, max_price=None, min_rating=None, sort=None):
    svc.cache.clear()
    return svc.search(q=q, category=category, min_price=min_price,
                      max_price=max_price, min_rating=min_rating, sort=sort)


def names(res):
    return [p["name"].lower() for p in res["results"]]


def test_health_reports_products():
    h = svc.health()
    assert h["status"] == "ok" and h["products"] > 0


def test_basic_search_finds_relevant_products():
    res = do_search("laptop")
    assert res["count"] > 0
    assert "laptop" in names(res)[0]


def test_and_match_is_preferred_over_or():
    res = do_search("gaming laptop")
    assert res["matchMode"] == "and"
    assert all("gaming" in str(p).lower() and "laptop" in str(p).lower() for p in res["results"])


def test_or_fallback_when_no_product_has_all_words():
    res = do_search("laptop headphones")
    assert res["matchMode"] == "or" and res["count"] > 0


@pytest.mark.parametrize("q", ["AND", "OR", "NOT", "NEAR", '"quoted', "wi-fi", "c++", "!!!"])
def test_special_characters_and_operators_do_not_crash(q):
    res = do_search(q)
    assert res["success"] is True


def test_punctuation_only_query_returns_nothing():
    assert do_search("!!!")["count"] == 0


def test_filters_are_applied():
    res = do_search("", min_price=100, max_price=300, min_rating=4.5)
    assert res["count"] > 0
    assert all(100 <= p["price"] <= 300 and p["rating"] >= 4.5 for p in res["results"])


def test_category_filter():
    res = do_search("", category="gaming")
    assert res["count"] > 0 and all(p["category"] == "Gaming" for p in res["results"])


def test_sorting_by_price():
    prices = [p["price"] for p in do_search("", sort="price_asc")["results"]]
    assert prices == sorted(prices)


def test_cache_is_used_on_repeat_query():
    svc.cache.clear()
    kwargs = dict(q="mouse", category=None, min_price=None, max_price=None, min_rating=None, sort=None)
    assert svc.search(**kwargs)["fromCache"] is False
    assert svc.search(**kwargs)["fromCache"] is True


def test_cache_respects_max_entries():
    c = svc.SimpleCache(ttl_seconds=60, max_entries=2)
    for k in "abc":
        c.set(k, k)
    assert c.get("a") is None and c.get("c") == "c"


def test_autocomplete_matches_words_inside_names():
    sugg = svc.autocomplete(q="wire")["suggestions"]
    assert sugg and all("wire" in s.lower() for s in sugg)


def test_autocomplete_multiword_and_empty():
    assert svc.autocomplete(q="wireless head")["suggestions"]
    assert svc.autocomplete(q="")["suggestions"] == []
    assert svc.autocomplete(q="AND")["success"] is True


def test_recommendations_exclude_self_and_share_category():
    base = svc.search(q="", category=None, min_price=None, max_price=None, min_rating=None, sort=None)["results"][0]
    res = svc.recommendations(base["id"])
    assert res["success"] and 0 < len(res["recommendations"]) <= 6
    assert all(r["id"] != base["id"] and r["category"] == base["category"] for r in res["recommendations"])


def test_recommendations_unknown_id():
    assert svc.recommendations(999999)["success"] is False
