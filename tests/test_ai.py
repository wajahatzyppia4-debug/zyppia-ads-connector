"""Zyppia SEO phase 4: AI answer visibility, Google updates over traffic, and the forecast. Everything is faked."""

from datetime import date, timedelta

import httpx
import pytest

from app.ads import AdsError
from app.seo_ai import AiVisibility, Engines, Forecast, Updates, _months
from app.seo_links import Search
from tests.test_flow import make_settings
from tests.test_seo import QUERY_PATH, make_seo

LAST = date.today() - timedelta(days=3)
HIT = LAST - timedelta(days=90)  # a core update that cost the site 40% of its clicks


def clicks_on(d, page):
    if page == "https://dxbtravel.com/safari/":
        return 70 if d < HIT else 30  # the page that lost
    return 30


def gsc(daily=clicks_on, sd_rows=()):
    def answer(params, body):
        s, e, dims = date.fromisoformat(body["startDate"]), date.fromisoformat(body["endDate"]), body["dimensions"]
        page_filter = next((f["expression"] for g in body.get("dimensionFilterGroups", []) for f in g["filters"]), None)
        agg = {}
        d = s
        while d <= e:
            for page in ("https://dxbtravel.com/safari/", "https://dxbtravel.com/burj/"):
                if page_filter and page != page_filter:
                    continue
                c = daily(d, page)
                key = tuple({"date": d.isoformat(), "page": page}.get(x, "") for x in dims)
                a = agg.setdefault(key, {"keys": list(key), "clicks": 0, "impressions": 0, "position": 5.0})
                a["clicks"] += c
                a["impressions"] += c * 20
            d += timedelta(days=1)
        if dims == ["query", "page"]:
            return {"rows": [{"keys": [q, p], "clicks": c, "impressions": i, "ctr": c / i, "position": pos}
                             for q, p, c, i, pos in sd_rows]}
        if dims == ["query"]:
            return {"rows": [{"keys": [q], "clicks": 5, "impressions": i, "ctr": 0.01, "position": pos}
                             for q, i, pos in [("zwore wallets", 900, 1.0), ("leather wallet pakistan", 800, 8.0),
                                               ("wallet", 700, 30.0), ("mens wallet price", 500, 12.0)]]}
        return {"rows": [dict(a, ctr=a["clicks"] / a["impressions"] if a["impressions"] else 0) for a in agg.values()]}
    return answer


def feed(items=None, fail=False):
    def http(method, url, **kw):
        if fail:
            raise httpx.ConnectError("blocked")
        return httpx.Response(200, json=items, request=httpx.Request(method, url))
    return http


INCIDENTS = [
    {"external_desc": "Released the core update", "begin": f"{HIT}T08:00:00+00:00",
     "end": f"{HIT + timedelta(days=14)}T08:00:00+00:00", "affected_products": [{"title": "Ranking"}]},
    {"external_desc": "Released the spam update", "begin": f"{HIT - timedelta(days=60)}T08:00:00+00:00",
     "end": f"{HIT - timedelta(days=58)}T08:00:00+00:00", "affected_products": [{"title": "Ranking"}]},
    {"external_desc": "Ranking is experiencing an ongoing issue", "begin": f"{HIT}T00:00:00+00:00",
     "affected_products": [{"title": "Ranking"}]},
    {"external_desc": "Crawling issue resolved", "begin": f"{HIT}T00:00:00+00:00",
     "affected_products": [{"title": "Crawling"}]},
]


def test_updates_overlay_finds_the_hit_and_the_pages_that_lost():
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc()})
    out = Updates(seo, feed(INCIDENTS)).report("grt", "dxbtravel.com", None, None, 3)
    assert out["updates_source"].endswith("(live)")
    assert [u["update"] for u in out["updates"]] == ["Released the core update", "Released the spam update"]
    core = out["updates"][0]
    assert core["type"] == "core" and core["clicks_change_pct"] == -40.0
    assert core["same_weeks_last_year_change_pct"] == 0.0 and core["verdict"] == "likely hit"
    assert core["pages_that_lost"][0]["page"] == "https://dxbtravel.com/safari/"
    assert core["pages_that_lost"][0]["change_pct"] < -50 and core["pages_that_gained"] == []
    spam = out["updates"][1]
    assert spam["verdict"] == "no clear effect (not adjusted for season)" and "pages_that_lost" not in spam
    assert out["summary"]["hit_by"] == ["Released the core update"]


def test_updates_fall_back_to_the_built_in_list():
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc()})
    ups, source = Updates(seo, feed(fail=True)).list()
    assert source.startswith("built-in") and ups[0]["start"] >= ups[-1]["start"]
    assert {"core", "spam"} <= {u["kind"] for u in ups}


def test_forecast_projects_trend_with_a_widening_range_and_quick_wins():
    start = LAST - timedelta(days=500)

    def growing(d, page):  # about 3% more clicks each month
        return round(50 * 1.03 ** ((d - start).days / 30.4))

    sd = [("leather wallet pakistan", "https://dxbtravel.com/burj/", 30, 3000, 8.0)]
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc(growing, sd)})
    upd = Updates(seo, feed(fail=True))
    out = Forecast(seo, upd).run("grt", "dxbtravel.com", 12, True)
    f = out["forecast"]
    assert len(f) == 12 and f[-1]["clicks"] > f[0]["clicks"] > out["history"][-1]["clicks"] * 0.95
    assert 2 <= out["trend"]["clicks_per_month_change_pct"] <= 4
    widths = [r["clicks_high"] / r["clicks_low"] for r in f]
    assert widths == sorted(widths) and all(r["clicks_low"] < r["clicks"] < r["clicks_high"] for r in f)
    assert out["quick_wins"]["extra_clicks_per_month_if_all_reached_target"] == 90  # (3000*10% - 30) / 3
    assert f[0]["clicks_with_quick_wins"] - f[0]["clicks"] == round(90 * 0.35 / 4)
    assert out["label"].startswith("ESTIMATE") and out["confidence"] in ("low", "medium")


def test_forecast_needs_four_full_months():
    days = {LAST - timedelta(days=i): {"clicks": 1, "impressions": 10, "position": 5} for i in range(70)}
    assert len(_months(days)) <= 2
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): lambda p, b: {"rows": []}})
    with pytest.raises(AdsError, match="at least 4"):
        Forecast(seo, Updates(seo, feed(fail=True))).run("grt", "dxbtravel.com", 6, False)


# ------------------------------------------------------------------ AI answers


def ai_http(calls):
    def http(method, url, headers=None, json=None, timeout=None, params=None):
        calls.append(url)
        if "generativelanguage" in url:
            assert headers["x-goog-api-key"] == "g" and json["tools"] == [{"google_search": {}}]
            prompt = json["contents"][0]["parts"][0]["text"]
            chunks = [{"web": {"uri": "https://vertexaisearch.cloud.google.com/x1", "title": "bagsbazar.pk"}},
                      {"web": {"uri": "https://vertexaisearch.cloud.google.com/x2", "title": "zwore.pk"}}]
            if "mens" in prompt:
                chunks = chunks[:1]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [
                {"text": "Top picks: Zwore and BagsBazar." if "leather" in prompt else "Try BagsBazar."}]},
                "groundingMetadata": {"groundingChunks": chunks}}]})
        if "perplexity" in url:
            return httpx.Response(200, json={"choices": [{"message": {"content": "BagsBazar is popular."}}],
                                             "search_results": [{"url": "https://www.bagsbazar.pk/w", "title": "w"}]})
        if "openai" in url:
            return httpx.Response(429, json={})
        if "brave" in url:
            return httpx.Response(200, json={"web": {"results": [
                {"url": "https://bagsbazar.pk/a", "title": "a"}, {"url": "https://www.zwore.pk/wallets/", "title": "b"}]}})
        raise AssertionError(url)
    return http


def vis(calls, **keys):
    settings = make_settings(connector="seo", **keys)
    http = ai_http(calls)
    seo, _ = make_seo({("gsc", "GET", "webmasters/v3/sites"): {"siteEntry": [
        {"siteUrl": "sc-domain:zwore.pk", "permissionLevel": "siteOwner"}]},
        ("gsc", "POST", "webmasters/v3/sites/sc-domain%3Azwore.pk/searchAnalytics/query"): gsc()})
    return AiVisibility(seo, Engines(settings, Search(keys.get("brave_api_key"), http), http))


def test_ai_visibility_reports_citations_names_and_competitors():
    calls = []
    v = vis(calls, gemini_api_key="g", perplexity_api_key="p", openai_api_key="o", brave_api_key="b")
    out = v.check("grt", "zwore.pk", [], None, ["Zwore"], ["bagsbazar.pk"], "Pakistan", "PK")
    # prompts come from Search Console: non-brand, two words or more, position 30 or better
    assert out["prompts"] == ["leather wallet pakistan", "mens wallet price in Pakistan"]
    g = out["results"]["gemini"]
    assert g[0] == {"prompt": "leather wallet pakistan", "cited": True, "cited_rank": 2, "cited_page": None,
                    "named_in_answer": True, "sources": 2, "competitors_cited": ["bagsbazar.pk"]}
    assert g[1]["cited"] is False and g[1]["named_in_answer"] is False
    assert out["summary"]["gemini"] == {"cited": "1 of 2", "named": "1 of 2"}
    assert out["summary"]["perplexity"] == {"cited": "0 of 2", "named": "0 of 2"}
    assert out["results"]["web_search"][0]["position"] == 2 and out["summary"]["web_search"] == {"in_top_20": "2 of 2"}
    assert out["results"]["chatgpt"][0]["error"].startswith("The chatgpt API's free limit")
    assert out["most_cited_other_sites"][0] == {"site": "bagsbazar.pk", "prompts": 2}
    assert out["label"].startswith("A SAMPLE")


def test_ai_visibility_without_keys_explains_and_names_missing_engines():
    with pytest.raises(AdsError, match="Gemini API key"):
        vis([]).check("grt", "zwore.pk", ["x y"], None, [], [], "", None)
    out = vis([], gemini_api_key="g").check("grt", "zwore.pk", ["best leather bags"], ["gemini", "chatgpt"], [], [], "",
                                            None)
    assert out["engines"] == ["gemini"] and out["not_set_up"] == ["chatgpt: no API key (DEPLOY.md, Phase 10)"]
    assert out["brand_names"] == ["zwore"]
