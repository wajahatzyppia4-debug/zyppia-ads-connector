"""Zyppia SEO connector (CONNECTOR=seo), phase 1. Google and websites are faked."""

from datetime import date, timedelta

import httpx
import pytest

from app import seo_crawl
from app.analytics import Analytics
from app.search_console import SearchConsole
from app.seo import Seo, ai_name, expected_ctr
from app.server import build_server
from tests.test_flow import make_settings, mcp_call, sign_in
from tests.test_phase5 import env

GSC = "https://www.googleapis.com/auth/webmasters.readonly"
SEO_TOOLS = {
    "seo_list_sites", "gsc_list_sites", "gsc_search_queries", "gsc_inspect_url", "gsc_sitemaps", "gsc_trends",
    "gsc_striking_distance", "gsc_cannibalisation", "gsc_index_audit", "ga4_list_properties", "ga4_report",
    "ga4_seo_report", "ga4_ai_referrals", "ga4_page_value", "site_crawl", "page_audit", "cwv_report",
    "seo_action_plan",
}
SEO_WRITE_TOOLS = {
    "wp_update_seo", "wp_edit_content", "wp_add_internal_links", "wp_set_schema", "wp_create_draft",
    "apply_change", "undo_change",
}
SEO_TOOLS |= SEO_WRITE_TOOLS | {
    "wp_list_sites", "wp_get_page", "wp_connect_site", "internal_link_suggestions", "content_gaps", "content_brief",
    "ai_readiness_audit", "link_prospects", "unlinked_mentions", "broken_link_opportunities", "free_link_sources",
    "outreach_draft", "link_check", "keyword_gaps", "seo_playbook", "ai_visibility_check", "algo_updates",
    "seo_forecast",
}
SITE = "sc-domain:dxbtravel.com"
SITES = {"siteEntry": [{"siteUrl": SITE, "permissionLevel": "siteOwner"}]}
QUERY_PATH = "webmasters/v3/sites/sc-domain%3Adxbtravel.com/searchAnalytics/query"


# ------------------------------------------------------------------ the connector itself


@pytest.mark.asyncio
async def test_seo_connector_reads_freely_and_only_wordpress_tools_change_things():
    server = build_server(make_settings(connector="seo"))
    tools = await server.list_tools()
    assert server.name == "Zyppia SEO"
    assert {t.name for t in tools} == SEO_TOOLS
    # change tools only preview; apply_change is the one tool that touches a website
    assert {t.name for t in tools if not t.annotations.readOnlyHint} == {"apply_change"}
    assert "seo_action_plan" in server.instructions and "list_accounts" not in server.instructions


@pytest.mark.asyncio
async def test_seo_sign_in_needs_search_console_permission():
    server = build_server(make_settings(connector="seo"))
    _, tokens = await sign_in(server, "wajahat@zyppia.test", scope=f"openid email {GSC}", asks=GSC)
    r = await mcp_call(server, tokens["access_token"], "tools/list")
    assert {t["name"] for t in r.json()["result"]["tools"]} == SEO_TOOLS
    server = build_server(make_settings(connector="seo"))
    cb, tokens = await sign_in(server, "wajahat@zyppia.test", scope="openid email", asks=GSC)
    assert cb.status_code == 400 and "Search Console" in cb.text and tokens is None


@pytest.mark.asyncio
async def test_ads_connector_is_unchanged():
    names = {t.name for t in await build_server(make_settings()).list_tools()}
    assert not names & {"seo_action_plan", "site_crawl", "gsc_trends"}
    assert {"gsc_search_queries", "ga4_create_property", "apply_change"} <= names


# ------------------------------------------------------------------ reading pages

PAGE = """<html lang="en"><head><title>Desert Safari Dubai | Evening Tours from AED 99</title>
<meta name="description" content="Book a desert safari in Dubai with dune bashing, BBQ dinner and hotel pickup. Free cancellation up to 24 hours before.">
<meta name="viewport" content="width=device-width">
<link rel="canonical" href="https://dxbtravel.com/desert-safari/">
<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Product","name":"Safari"},{"@type":"FAQPage"}]}</script>
</head><body><nav><a href="/">Home</a></nav>
<h1>Desert Safari Dubai</h1>
<p>Our evening desert safari in Dubai picks you up from your hotel and includes dune bashing, camel rides and dinner.</p>
<h2>What is included?</h2><p>Pickup, drinks and a BBQ dinner.</p>
<h2>Prices</h2><p>From AED 99.</p><h2>How long is it?</h2><p>About six hours.</p>
<a href="/tours/">All tours</a> <a href="https://tripadvisor.com/x" rel="nofollow">Reviews</a>
<img src="a.jpg" alt="Dunes"><img src="b.jpg">
</body></html>"""


def test_parse_reads_what_seo_needs():
    p = seo_crawl.parse(PAGE, "https://dxbtravel.com/desert-safari/")
    assert p["title"].startswith("Desert Safari Dubai") and p["h1"] == ["Desert Safari Dubai"]
    assert p["canonical"] == "https://dxbtravel.com/desert-safari/" and not p["noindex"]
    assert set(p["schema"]) == {"Product", "FAQPage"}
    assert {l["url"] for l in p["internal_links"]} == {"https://dxbtravel.com/", "https://dxbtravel.com/tours/"}
    assert p["external_links"][0]["nofollow"] and p["images_missing_alt"] == 1
    assert p["paragraphs"][0].startswith("Our evening desert safari")


def fake_site(pages):
    """pages: {url: (status, body) or (status, body, redirect_to)}"""

    def fetch(url, want="html"):
        url = seo_crawl.norm(url)
        status, body, *rest = pages.get(url, (404, ""))
        final = rest[0] if rest else url
        return {"url": url, "final_url": final, "status": status, "redirects": [f"301 {url}"] if rest else [],
                "content_type": "text/html", "body": body if status < 400 else "", "ms": 120, "x_robots": ""}

    return fetch


def html(title, h1="Heading", words=400, links=(), extra=""):
    body = " ".join(["word"] * words)
    a = "".join(f'<a href="{l}">link</a>' for l in links)
    return (f"<html><head><title>{title}</title><meta name='viewport' content='x'>{extra}</head>"
            f"<body><h1>{h1}</h1><p>{body}</p>{a}</body></html>")


def test_crawl_finds_and_ranks_issues(monkeypatch):
    home = "https://dxbtravel.com/"
    pages = {
        home: (200, html("Dubai Desert Safari and City Tours | DXB Travel",
                         links=["/a/", "/b/", "/old/", "/gone/", "/private/"])),
        "https://dxbtravel.com/robots.txt": (200, "User-agent: *\nDisallow: /private/\nUser-agent: GPTBot\nDisallow: /\n"
                                                   "Sitemap: https://dxbtravel.com/sitemap.xml\n"),
        "https://dxbtravel.com/sitemap.xml": (200, "<urlset><url><loc>https://dxbtravel.com/</loc></url>"
                                                   "<url><loc>https://dxbtravel.com/a/</loc></url>"
                                                   "<url><loc>https://dxbtravel.com/hidden/</loc></url></urlset>"),
        "https://dxbtravel.com/a/": (200, html("Same title for two pages here", words=120, links=["/"])),
        "https://dxbtravel.com/b/": (200, html("Same title for two pages here", h1="", links=["/"])),
        "https://dxbtravel.com/old/": (200, "", "https://dxbtravel.com/b/"),
        "https://dxbtravel.com/hidden/": (200, html("Hidden page that nobody links to",
                                                    extra="<meta name='robots' content='noindex'>")),
    }
    monkeypatch.setattr(seo_crawl, "safe_fetch", fake_site(pages))
    out = seo_crawl.crawl(home, 20)
    found = {i["issue"]: i for i in out["issues"]}
    assert {"broken", "broken_links", "duplicate_title", "missing_h1", "thin_content", "noindex",
            "sitemap_not_ok", "redirected_links", "missing_description"} <= set(found)
    assert found["broken_links"]["examples"][0] == {"broken": "https://dxbtravel.com/gone/", "linked_from": [home]}
    assert out["issues"][0]["severity"] == "high"
    assert out["blocked_by_robots_txt"] == ["https://dxbtravel.com/private/"]
    assert out["robots"]["blocked_crawlers"] == ["GPTBot"] and out["sitemap"]["urls_found"] == 3


def test_page_audit_against_a_search(monkeypatch):
    monkeypatch.setattr(seo_crawl, "safe_fetch", fake_site({"https://dxbtravel.com/desert-safari/": (200, PAGE)}))
    ranking = [{"query": "desert safari dubai", "impressions": 900}, {"query": "hot air balloon dubai", "impressions": 300}]
    out = seo_crawl.audit_page("https://dxbtravel.com/desert-safari/", "desert safari dubai", ranking)
    fixes = {f["check"] for f in out["to_fix"]}
    assert "Target search 'desert safari dubai' is in the title" in out["passed"]
    assert any(f.startswith("Enough depth") for f in fixes)
    assert [q["query"] for q in out["searches_not_covered_on_page"]] == ["hot air balloon dubai"]
    assert 0 < out["score"] < 100


def test_pagespeed_reads_field_data_and_fixes(monkeypatch):
    data = {"loadingExperience": {"overall_category": "SLOW", "metrics": {
        "LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 4100, "category": "SLOW"},
        "INTERACTION_TO_NEXT_PAINT": {"percentile": 150, "category": "FAST"},
        "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 5, "category": "FAST"}}},
        "lighthouseResult": {"categories": {"performance": {"score": 0.42}}, "audits": {
            "render-blocking-resources": {"title": "Eliminate render-blocking resources", "score": 0.2,
                                          "details": {"type": "opportunity", "overallSavingsMs": 1200}}}}}
    seen = {}

    def get(url, params=None, timeout=None):
        seen.update(params)
        return httpx.Response(200, json=data)

    monkeypatch.setattr(seo_crawl, "check_url", lambda u: u)
    monkeypatch.setattr(seo_crawl.httpx, "get", get)
    out = seo_crawl.pagespeed("https://dxbtravel.com/", api_key="k")
    assert seen["key"] == "k" and out["lab_performance_score"] == 42
    assert out["real_users_this_page"]["CLS"]["p75"] == 0.05
    assert out["passes_core_web_vitals"] is False and out["failing"] == ["LCP"]
    assert out["top_fixes"][0]["saves_ms"] == 1200


# ------------------------------------------------------------------ Search Console and GA4 analysis


def gsc_answer(now_rows, before_rows=None):
    """Answers searchAnalytics queries: rows for the recent period, before_rows for an earlier one."""
    recent_end = (date.today() - timedelta(days=3)).isoformat()

    def answer(params, body):
        rows = now_rows if body["endDate"] == recent_end else (before_rows or [])
        dims = body["dimensions"]
        agg = {}
        for r in rows:  # Google adds up rows that share the asked-for dimensions
            k = tuple(r[d] for d in dims)
            a = agg.setdefault(k, {"keys": list(k), "clicks": 0, "impressions": 0, "position": r["position"]})
            a["clicks"] += r["clicks"]
            a["impressions"] += r["impressions"]
        return {"rows": [dict(a, ctr=a["clicks"] / a["impressions"]) for a in agg.values()]}

    return answer


def make_seo(routes):
    w, _, apis = env({("gsc", "GET", "webmasters/v3/sites"): SITES, **routes})
    sc = SearchConsole(apis)
    return Seo(make_settings(connector="seo"), sc, Analytics(w, apis)), apis


NOW = [
    {"query": "desert safari dubai", "page": "https://dxbtravel.com/safari/", "clicks": 20, "impressions": 2000, "position": 8.2},
    {"query": "desert safari dubai", "page": "https://dxbtravel.com/blog/safari-tips/", "clicks": 5, "impressions": 900, "position": 14.0},
    {"query": "burj khalifa tickets", "page": "https://dxbtravel.com/burj/", "clicks": 90, "impressions": 1000, "position": 2.1},
    {"query": "dhow cruise marina", "page": "https://dxbtravel.com/dhow/", "clicks": 1, "impressions": 400, "position": 6.0},
]


def test_striking_distance_and_cannibalisation():
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc_answer(NOW)})
    sd = seo.striking_distance("grt", "dxbtravel.com", 28, 30, 4, 20, None, 50)
    assert [(r["query"], r["page"]) for r in sd["rows"]] == [
        ("desert safari dubai", "https://dxbtravel.com/safari/"),
        ("desert safari dubai", "https://dxbtravel.com/blog/safari-tips/"),
        ("dhow cruise marina", "https://dxbtravel.com/dhow/")]
    assert sd["rows"][0]["estimated_extra_clicks_at_position_3"] == 180
    can = seo.cannibalisation("grt", "dxbtravel.com", 90, 50, 10)
    assert [c["query"] for c in can["queries"]] == ["desert safari dubai"]
    assert can["queries"][0]["keep_as_main"] == "https://dxbtravel.com/safari/"


def test_trends_compare_periods():
    before = [dict(NOW[0], impressions=500, clicks=40, position=5.0),
              {"query": "abu dhabi day trip", "page": "x", "clicks": 30, "impressions": 600, "position": 4.0}]
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc_answer(NOW, before)})
    t = seo.trends("grt", "dxbtravel.com", "query", 28, "previous", 20, 10)
    assert t["gaining_impressions"][0]["query"] == "desert safari dubai"
    assert t["gaining_impressions"][0]["impressions_change"] == 2900 - 500
    assert {r["query"] for r in t["new"]} == {"burj khalifa tickets", "dhow cruise marina"}
    assert t["lost"][0]["query"] == "abu dhabi day trip"
    assert t["losing_clicks"][0]["query"] == "abu dhabi day trip"


def test_ai_referrals_groups_by_assistant():
    def ga(params, body):
        dims = [d["name"] for d in body.get("dimensions", [])]
        assert body.get("dimensionFilter", {"filter": {"fieldName": "sessionSource"}})["filter"]["fieldName"] == "sessionSource"
        if dims == ["sessionSource", "landingPage"]:
            vals = [("chatgpt.com", "/safari/", 30), ("perplexity.ai", "/burj/", 5), ("chat.openai.com", "/", 3)]
            return {"dimensionHeaders": [{"name": "sessionSource"}, {"name": "landingPage"}],
                    "metricHeaders": [{"name": n, "type": "TYPE_INTEGER"} for n in ("sessions", "engagedSessions", "keyEvents")],
                    "rows": [{"dimensionValues": [{"value": s}, {"value": p}],
                              "metricValues": [{"value": str(n)}, {"value": "1"}, {"value": "0"}]} for s, p, n in vals]}
        if dims == ["yearMonth", "sessionSource"]:
            return {"dimensionHeaders": [{"name": "yearMonth"}, {"name": "sessionSource"}],
                    "metricHeaders": [{"name": "sessions", "type": "TYPE_INTEGER"}],
                    "rows": [{"dimensionValues": [{"value": "202611"}, {"value": "chatgpt.com"}], "metricValues": [{"value": "33"}]}]}
        return {"metricHeaders": [{"name": "sessions", "type": "TYPE_INTEGER"}], "rows": [{"metricValues": [{"value": "1000"}]}]}

    seo, _ = make_seo({("ga_data", "POST", "v1beta/properties/501:runReport"): ga})
    out = seo.ai_referrals("grt", "501", 90, 10)
    assert out["ai_sessions"] == 38 and out["share_of_all_sessions"] == 0.038
    assert list(out["by_assistant"]) == ["ChatGPT", "Perplexity"] and out["by_assistant"]["ChatGPT"]["sessions"] == 33
    assert out["by_month"] == {"202611": {"ChatGPT": 33}}


def test_action_plan_ranks_quick_wins_first():
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc_answer(NOW)})
    plan = seo.action_plan("grt", "dxbtravel.com", None, 28, 0, 10)
    kinds = [a["type"] for a in plan["actions"]]
    assert plan["actions"][0]["rank"] == 1
    assert plan["actions"][0]["target"] == "https://dxbtravel.com/safari/"
    assert {"improve_page", "rewrite_title", "fix_cannibalisation"} <= set(kinds)
    scores = [a["priority_score"] for a in plan["actions"]]
    assert scores == sorted(scores, reverse=True)


def test_index_audit_flags_problems():
    def inspect(params, body):
        bad = "old" in body["inspectionUrl"]
        return {"inspectionResult": {"indexStatusResult": {
            "verdict": "NEUTRAL" if bad else "PASS",
            "coverageState": "Crawled - currently not indexed" if bad else "Submitted and indexed",
            "googleCanonical": body["inspectionUrl"], "userCanonical": body["inspectionUrl"],
            "lastCrawlTime": "2026-11-20T00:00:00Z"}}}

    seo, _ = make_seo({("gsc", "POST", "v1/urlInspection/index:inspect"): inspect})
    out = seo.index_audit("grt", "dxbtravel.com", ["https://dxbtravel.com/", "https://dxbtravel.com/old/"], 10, None)
    assert out["inspected"] == 2 and out["by_status"]["Submitted and indexed"]["count"] == 1
    assert out["problems"] == [{"url": "https://dxbtravel.com/old/", "found_via": "given",
                                "problems": ["not indexed: Crawled - currently not indexed"], "details_link": None}]


def test_helpers():
    assert expected_ctr(1.2) == 0.28 and expected_ctr(15) == 0.01 and expected_ctr(40) == 0.003
    assert ai_name("chat.openai.com") == "ChatGPT" and ai_name("gemini.google.com") == "Gemini"
    assert seo_crawl.norm("HTTPS://DXBtravel.com#top") == "https://dxbtravel.com/"


@pytest.mark.asyncio
async def test_health_answers_on_both_paths():
    from tests.test_flow import BASE, fresh_app
    app = fresh_app(build_server(make_settings(connector="seo")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
        for path in ("/health", "/healthz"):
            r = await c.get(path)
            assert r.status_code == 200 and r.json() == {"ok": True}
