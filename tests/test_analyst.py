"""Analyst tools: position analysis, auction insights, GA4 funnel and audiences, analyst report, keyword research."""

import pytest

from app.ads import AdsError
from app.analyst import Analyst, merge_keywords, paid_organic_overlap
from app.analytics import Analytics
from app.ga4_insights import Ga4Insights, audience_body, funnel_table
from app.positions import PositionAnalysis, auction_insights, campaign_verdicts, keyword_verdicts, parse_auction_insights
from tests.test_phase5 import FakeApis
from tests.test_writes import ACCT, make

U = "w@z.test"
CID = "399-355-6480"


def camp(**kw):
    base = {"campaign.id": 11, "campaign.name": "Safari", "campaign.bidding_strategy_type": "MANUAL_CPC",
            "campaign_budget.amount_micros": 100_000_000, "metrics.cost_micros": 3_000_000_000,
            "metrics.conversions": 30, "metrics.impressions": 10000, "metrics.search_impression_share": 0.5,
            "metrics.search_top_impression_share": 0.4, "metrics.search_budget_lost_impression_share": 0.0,
            "metrics.search_rank_lost_impression_share": 0.0, "metrics.absolute_top_impression_percentage": 0.3}
    base.update(kw)
    return base


def kw(**k):
    base = {"campaign.id": 11, "campaign.name": "Safari", "ad_group.id": 5, "ad_group.name": "Desert",
            "ad_group_criterion.criterion_id": 9, "ad_group_criterion.keyword.text": "desert safari",
            "ad_group_criterion.effective_cpc_bid_micros": 2_000_000, "ad_group_criterion.quality_info.quality_score": 8,
            "metrics.cost_micros": 500_000_000, "metrics.conversions": 10, "metrics.impressions": 2000,
            "metrics.search_rank_lost_impression_share": 0.1, "metrics.search_top_impression_share": 0.8,
            "metrics.absolute_top_impression_percentage": 0.5}
    base.update(k)
    return base


def test_budget_limited_winner_gets_budget_raise():
    fs = campaign_verdicts(camp(**{"metrics.search_budget_lost_impression_share": 0.35}), 100.0, "AED", 8, CID)
    f = next(f for f in fs if f["type"] == "budget")
    assert f["priority"] == "high" and f["fix_with"]["tool"] == "update_budget"
    assert f["fix_with"]["arguments"] == {"customer_id": CID, "campaign_id": "11", "daily_amount": 130.0}


def test_budget_limited_but_expensive_says_fix_waste_first():
    fs = campaign_verdicts(camp(**{"metrics.search_budget_lost_impression_share": 0.35, "metrics.conversions": 10}),
                           100.0, "AED", 8, CID)  # 300 per conversion vs 100 target
    f = next(f for f in fs if f["type"] == "budget")
    assert "fix_with" not in f and "Don't add budget" in f["action"]


def test_rank_loss_with_low_quality_blames_quality_not_bid():
    fs = campaign_verdicts(camp(**{"metrics.search_rank_lost_impression_share": 0.6}), 100.0, "AED", 4.2, CID)
    f = next(f for f in fs if f["type"] == "ad rank")
    assert "quality, not a higher bid" in f["action"]


def test_rank_loss_on_target_cpa_loosens_target():
    fs = campaign_verdicts(camp(**{"metrics.search_rank_lost_impression_share": 0.4,
                                   "campaign.bidding_strategy_type": "TARGET_CPA",
                                   "campaign.target_cpa.target_cpa_micros": 80_000_000}), 100.0, "AED", 7, CID)
    f = next(f for f in fs if f["type"] == "ad rank")
    assert f["fix_with"]["tool"] == "set_bidding_strategy" and f["fix_with"]["arguments"]["target_cpa"] == 92.0


def test_bottom_of_page_is_flagged():
    fs = campaign_verdicts(camp(**{"metrics.search_impression_share": 0.8, "metrics.search_top_impression_share": 0.2}),
                           100.0, "AED", 8, CID)
    assert any(f["type"] == "position" for f in fs)


def test_keyword_verdicts_pause_waste_and_raise_winners():
    waste = keyword_verdicts(kw(**{"metrics.conversions": 0, "metrics.cost_micros": 200_000_000}), 100.0, "AED",
                             "MANUAL_CPC", CID)
    assert waste[0]["type"] == "waste" and waste[0]["fix_with"]["arguments"]["ids"] == ["5~9"]
    win = keyword_verdicts(kw(**{"metrics.search_rank_lost_impression_share": 0.45}), 100.0, "AED", "MANUAL_CPC", CID)
    f = next(f for f in win if f["type"] == "raise_bid")
    assert f["fix_with"]["arguments"]["bids"] == [{"id": "5~9", "cpc_bid": 2.3}] and f["priority"] == "high"
    smart = keyword_verdicts(kw(**{"metrics.search_rank_lost_impression_share": 0.45}), 100.0, "AED", "TARGET_CPA", CID)
    assert "fix_with" not in next(f for f in smart if f["type"] == "raise_bid")


def test_low_quality_keyword_names_the_weak_part():
    fs = keyword_verdicts(kw(**{"ad_group_criterion.quality_info.quality_score": 3,
                                "ad_group_criterion.quality_info.post_click_quality_score": "BELOW_AVERAGE"}),
                          100.0, "AED", "MANUAL_CPC", CID)
    q = next(f for f in fs if f["type"] == "quality")
    assert "landing page" in q["finding"] and "page about exactly this" in q["action"]


def test_position_analysis_run_and_field_fallback():
    w, ads = make([(" FROM keyword_view ", [kw(**{"metrics.search_rank_lost_impression_share": 0.5})]),
                   (" FROM campaign ", [camp(**{"metrics.search_budget_lost_impression_share": 0.3})])])
    orig = ads.search

    def picky(grt, acct, query, max_rows):  # Google refuses an optional campaign field
        if "FROM campaign " in query and "target_roas" in query:
            raise RuntimeError("UNRECOGNIZED_FIELD")
        return orig(grt, acct, query, max_rows)

    ads.search = picky
    out = PositionAnalysis(ads, "grt", ACCT, 30).run()
    assert out["cost_per_conversion_used"] == 100.0
    assert out["campaigns"][0]["lost_to_budget_%"] == 30.0 and out["campaigns"][0]["avg_quality_score"] == 8.0
    assert out["actions"][0]["priority"] == "high"
    assert {a["type"] for a in out["actions"]} >= {"budget", "raise_bid"}
    assert any("weren't available" in n for n in out["notes"])
    assert all("_impact" not in a for a in out["actions"])


def test_position_analysis_no_search_campaigns():
    _, ads = make([])
    assert "No running Search campaigns" in PositionAnalysis(ads, "grt", ACCT, 30).run()["note"]


AI_CSV = """Auction insights report
"1 November 2026 - 30 November 2026"
Display URL domain\tImpr. share\tOverlap rate\tPosition above rate\tTop of page rate\tAbs. Top of page rate\tOutranking share
You\t35.20%\t--\t--\t60.00%\t20.00%\t--
rival.com\t55.00%\t70.00%\t65.00%\t80.00%\t45.00%\t20.00%
small.com\t< 10%\t12.00%\t10.00%\t30.00%\t5.00%\t33.00%
"""


def test_auction_insights_parses_google_download():
    rows = parse_auction_insights(AI_CSV)
    assert rows[0]["is_you"] and rows[0]["impression_share"] == pytest.approx(0.352)
    assert rows[2]["impression_share"] == 0.05
    out = auction_insights(AI_CSV)
    assert out["findings"][0]["competitor"] == "rival.com" and out["findings"][0]["priority"] == "high"
    assert out["segments"][0]["competitors"][0]["threat_score"] == pytest.approx(35.8)
    with pytest.raises(AdsError, match="Auction insights"):
        parse_auction_insights("hello,world\n1,2")


def test_auction_insights_comma_csv_with_campaign_column():
    text = ("Campaign,Display URL domain,Impression share,Overlap rate,Position above rate,Top of page rate,"
            "Abs. Top of page rate,Outranking share\nSafari,You,40%,--,--,50%,10%,--\n"
            "Safari,rival.com,30%,50%,55%,60%,30%,40%\n")
    out = auction_insights(text)
    assert out["segments"][0]["segment"] == "Safari"
    assert any("above you 55.0%" in f["finding"] for f in out["findings"])


# ------------------------------------------------------------------ GA4 funnel and audiences

STEPS = ["view_item", "add_to_cart", "begin_checkout", "purchase"]


def test_funnel_table_finds_organic_cart_leak():
    overall = {"view_item": 2000, "add_to_cart": 500, "begin_checkout": 250, "purchase": 125}
    by = {"Organic Search": {"view_item": 1000, "add_to_cart": 300, "begin_checkout": 60, "purchase": 20},
          "Paid Search": {"view_item": 800, "add_to_cart": 180, "begin_checkout": 170, "purchase": 100},
          "Email": {"view_item": 5, "add_to_cart": 1}}
    t = funnel_table(STEPS, overall, by, 30, "channel")
    top = t["leaks"][0]
    assert (top["segment"], top["from"], top["to"]) == ("Organic Search", "add_to_cart", "begin_checkout")
    assert all(l["segment"] != "Email" for l in t["leaks"])  # too small
    assert not t["missing_steps"]


def runreport(params, body):
    dims = [d["name"] for d in body["dimensions"]]
    seg = {"Organic Search": {"view_item": 1000, "add_to_cart": 300, "begin_checkout": 60, "purchase": 20},
           "Paid Search": {"view_item": 800, "add_to_cart": 180, "begin_checkout": 170, "purchase": 100}}
    rows = []
    if dims == ["eventName"]:
        tot = {}
        for c in seg.values():
            for e, n in c.items():
                tot[e] = tot.get(e, 0) + n
        rows = [{"dimensionValues": [{"value": e}], "metricValues": [{"value": str(n)}]} for e, n in tot.items()]
    else:
        rows = [{"dimensionValues": [{"value": s}, {"value": e}], "metricValues": [{"value": str(n)}]}
                for s, c in seg.items() for e, n in c.items()]
    return {"dimensionHeaders": [{"name": d} for d in dims], "metricHeaders": [{"name": "totalUsers", "type": "TYPE_INTEGER"}],
            "rows": rows}


AUD = "v1alpha/properties/501/audiences"
LINKS = ("ga_admin", "GET", "v1beta/properties/501/googleAdsLinks")


def ga_env(links=None, audiences=None):
    w, ads, apis = None, None, None
    from tests.test_phase5 import env
    w, ads, apis = env({("ga_data", "POST", "v1beta/properties/501:runReport"): runreport,
                        ("ga_admin", "GET", AUD): {"audiences": audiences or []},
                        LINKS: {"googleAdsLinks": links if links is not None else
                                [{"customerId": "3993556480", "adsPersonalizationEnabled": True}]}})
    return w, ads, apis, Ga4Insights(Analytics(w, apis))


def test_funnel_suggests_organic_cart_abandoner_audience():
    _, _, apis, gi = ga_env()
    out = gi.funnel("grt", "501", {"funnel": "ecommerce"})
    s = out["suggested_audiences"][0]
    assert s["audience"]["arguments"]["channel"] == "Organic Search"
    assert s["audience"]["arguments"]["recipe"] == "cart_abandoners" or \
        s["audience"]["arguments"].get("include_events") == ["add_to_cart"]
    body = apis.calls[0][4]
    assert body["dimensionFilter"]["filter"]["inListFilter"]["values"] == STEPS


def test_funnel_reports_missing_tracking():
    _, _, _, gi = ga_env()
    out = gi.funnel("grt", "501", {"steps": ["view_item", "add_to_cart", "refund"]})
    assert out["problems"] and "refund" in out["problems"][0]


def test_audience_body_shape():
    b = audience_body("Organic cart", "d", ["add_to_cart"], ["purchase"], 30, "Organic Search", "sessionDefaultChannelGroup")
    inc, exc = b["filterClauses"]
    assert inc["clauseType"] == "INCLUDE" and inc["simpleFilter"]["scope"] == "AUDIENCE_FILTER_SCOPE_WITHIN_SAME_SESSION"
    groups = inc["simpleFilter"]["filterExpression"]["andGroup"]["filterExpressions"]
    assert all("orGroup" in g for g in groups)  # GA4: top-level andGroup may only hold orGroups
    assert groups[1]["orGroup"]["filterExpressions"][0]["dimensionOrMetricFilter"]["stringFilter"]["value"] == "Organic Search"
    assert exc["clauseType"] == "EXCLUDE" and b["exclusionDurationMode"] == "EXCLUDE_PERMANENTLY"
    with pytest.raises(AdsError):
        audience_body("x", "d", ["bad event!"], [], 30, None, "x")
    with pytest.raises(AdsError):
        audience_body("x", "d", ["a"], [], 600, None, "x")


def test_create_audience_preview_apply_and_undo_archives():
    w, _, apis, gi = ga_env()
    ch = gi.create_audience("grt", "501", {"recipe": "cart_abandoners", "channel": "Organic Search"})
    assert ch.title == "Create GA4 audience 'Organic Search - Cart Abandoners'"
    p = w.preview(U, "grt", ch)
    assert p["confirm_token"] and not any("isn't linked" in x for x in p["warnings"])
    out = w.apply(U, "grt", p["confirm_token"], False)
    assert out["status"] == "done"
    post = [c for c in apis.calls if c[1] == "POST" and c[2] == AUD][0]
    assert post[4]["membershipDurationDays"] == 30
    undo = w.sealer.unseal("undo", out["undo_token"])
    assert undo["g"][0]["p"].endswith(":archive") and undo["g"][0]["m"] == "POST"


def test_create_audience_warns_without_ads_link_and_blocks_duplicates():
    _, _, _, gi = ga_env(links=[])
    ch = gi.create_audience("grt", "501", {"include_events": ["generate_lead"], "name": "Leads"})
    assert any("isn't linked" in x for x in ch.warnings)
    _, _, _, gi = ga_env(audiences=[{"displayName": "Leads"}])
    with pytest.raises(AdsError, match="already has"):
        gi.create_audience("grt", "501", {"include_events": ["generate_lead"], "name": "leads"})
    with pytest.raises(AdsError, match="Unknown recipe"):
        gi.create_audience("grt", "501", {"recipe": "nope"})


# ------------------------------------------------------------------ report and keywords

def test_paid_organic_overlap():
    paid = [{"keyword": "Desert Safari", "cost": 500.0}]
    organic = [{"query": "desert safari", "clicks": 300, "impressions": 5000, "ctr": 0.06, "position": 1.4},
               {"query": "dune bashing dubai", "clicks": 5, "impressions": 900, "ctr": 0.005, "position": 7.0}]
    out = paid_organic_overlap(paid, organic)
    assert out[0]["type"] == "paid_vs_organic"
    assert out[1]["keywords"] == ["dune bashing dubai"]


def test_merge_keywords_scores_and_marks_existing():
    kp = [{"keyword": "desert safari dubai", "avg_monthly_searches": 1000, "competition": "HIGH"}]
    gsc = [{"query": "desert safari dubai", "impressions": 300, "clicks": 10, "position": 5.0},
           {"query": "camel ride", "impressions": 60, "clicks": 1, "position": 9.0}]
    terms = [{"search_term_view.search_term": "evening safari", "metrics.clicks": 4, "metrics.cost_micros": 20_000_000,
              "metrics.conversions": 2}]
    ideas = merge_keywords(kp, gsc, terms, {"camel ride"}, ["safari"])
    assert ideas[0]["keyword"] == "desert safari dubai" and ideas[0]["sources"] == ["keyword_planner", "search_console"]
    assert next(i for i in ideas if i["keyword"] == "camel ride")["already_a_keyword"]


def test_analyst_report_combines_sources():
    w, ads, apis, gi = ga_env()
    ads.rows_for = [(" FROM keyword_view ", [kw()]),
                    (" FROM campaign ", [camp(**{"metrics.search_budget_lost_impression_share": 0.4})]),
                    ("FROM conversion_action", [{"conversion_action.name": "Lead", "conversion_action.status": "ENABLED",
                                                 "conversion_action.primary_for_goal": True}])]
    out = Analyst(w, gi, None).report(U, "grt", {"customer_id": CID, "ga4_property": "501", "site": None})
    sources = {a["source"] for a in out["top_actions"]}
    assert "GA4 funnel" in sources and any("position" in s or "health" in s for s in sources)
    assert out["top_actions"][0]["priority"] == "high"
    assert any("Search Console" in s for s in out["skipped"])


def test_keyword_research_without_planner_access():
    w, ads = make([("FROM search_term_view", [
        {"search_term_view.search_term": "evening safari", "metrics.clicks": 4, "metrics.cost_micros": 20_000_000,
         "metrics.conversions": 2},
        {"search_term_view.search_term": "free safari", "metrics.clicks": 9, "metrics.cost_micros": 30_000_000,
         "metrics.conversions": 0}]),
        ("FROM ad_group_criterion", [{"ad_group_criterion.keyword.text": "desert safari"}])])
    out = Analyst(w, None, None).keywords(U, "grt", {"customer_id": CID})
    assert out["new_keyword_ideas"][0]["keyword"] == "evening safari"
    assert out["negative_keyword_candidates"][0]["search_term"] == "free safari"
    assert any("Keyword Planner" in n for n in out["notes"])
