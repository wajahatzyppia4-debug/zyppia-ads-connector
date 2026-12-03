"""Analyst steps 3-5: one "what should we do next" report across Google Ads, GA4 and Search Console,
competitor data from an Auction insights download, and keyword research that mixes every free source.

Everything here only reads. Each suggested action names the change tool that would make it; calling
that tool previews it, and apply_change makes it after the person agrees.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Annotated, Any, Literal

from pydantic import Field

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import research
from .ads import Account, AdsError, pretty_id
from .ga4_insights import Ga4Insights
from .health import HealthCheck
from .positions import PRIORITY, PositionAnalysis, auction_insights as read_auction_insights
from .search_console import SearchConsole, opportunities, period as gsc_period
from .writes import CID, Writer

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower()).split())


def _m(v: Any) -> float:
    return round((v or 0) / 1_000_000, 2)


def paid_organic_overlap(paid: list[dict[str, Any]], organic: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Paid keywords where the site already ranks at the top organically, and organic searches with room to grow
    that aren't paid keywords yet."""
    org = {norm(r["query"]): r for r in organic if r.get("query")}
    paid_texts = {norm(k["keyword"]) for k in paid if k.get("keyword")}
    out: list[dict[str, Any]] = []
    for k in paid:
        o = org.get(norm(k.get("keyword")))
        if o and o["position"] <= 2 and o["clicks"] >= 20 and (k.get("cost") or 0) > 0:
            out.append({
                "priority": "low", "type": "paid_vs_organic", "source": "Search Console + Google Ads",
                "finding": f"You already rank #{o['position']:.0f} on Google for '{k['keyword']}' ({o['clicks']} free "
                           f"clicks), and also pay {k['cost']:,.2f} for it in ads.",
                "action": "Test lowering this keyword's bid for 2 weeks and watch total conversions. Keep it if it's "
                          "the brand name and competitors bid on it.",
            })
    new = [r for r in opportunities(organic) if norm(r["query"]) not in paid_texts][:10]
    if new:
        out.append({
            "priority": "medium", "type": "new_keywords", "source": "Search Console",
            "finding": "Real searches where the site shows on page 1-2 but gets few clicks, and you don't bid on them: "
                       + ", ".join(f"'{r['query']}' ({r['impressions']} views, position {r['position']})" for r in new) + ".",
            "action": "Add the relevant ones as phrase or exact keywords in the matching ad group (add_keywords).",
            "keywords": [r["query"] for r in new],
        })
    return out


def merge_keywords(kp: list[dict[str, Any]], gsc: list[dict[str, Any]], terms: list[dict[str, Any]],
                   existing: set[str], seeds: list[str]) -> list[dict[str, Any]]:
    ideas: dict[str, dict[str, Any]] = {}

    def item(text: str) -> dict[str, Any]:
        key = norm(text)
        if key not in ideas:
            ideas[key] = {"keyword": text.strip().lower(), "sources": [], "already_a_keyword": key in existing}
        return ideas[key]

    for k in kp:
        i = item(k["keyword"])
        i["sources"].append("keyword_planner")
        i.update({"monthly_searches": k.get("avg_monthly_searches"), "competition": k.get("competition"),
                  "top_of_page_bid_low": k.get("top_of_page_bid_low"), "top_of_page_bid_high": k.get("top_of_page_bid_high")})
    for r in gsc:
        i = item(r["query"])
        i["sources"].append("search_console")
        i.update({"organic_impressions": r["impressions"], "organic_clicks": r["clicks"],
                  "organic_position": r["position"]})
    for t in terms:
        i = item(t["search_term_view.search_term"])
        i["sources"].append("your_search_terms")
        i.update({"paid_clicks": t.get("metrics.clicks"), "paid_cost": _m(t.get("metrics.cost_micros")),
                  "paid_conversions": round(t.get("metrics.conversions") or 0, 1)})
    seed_words = {w for s in seeds for w in norm(s).split()}
    for i in ideas.values():
        score = (i.get("monthly_searches") or 0) + (i.get("organic_impressions") or 0) / 3
        score += (i.get("paid_conversions") or 0) * 500
        if seed_words and seed_words & set(i["keyword"].split()):
            score *= 1.5
        if len(i["sources"]) > 1:
            score *= 1.3
        i["score"] = round(score, 1)
    return sorted(ideas.values(), key=lambda i: -i["score"])


class Analyst:
    def __init__(self, w: Writer, gi: Ga4Insights | None, sc: SearchConsole | None):
        self.w, self.ads, self.gi, self.sc = w, w.ads, gi, sc

    def report(self, user: str, grt: str, a: dict[str, Any]) -> dict[str, Any]:
        acct: Account = self.ads.account(user, grt, a["customer_id"])
        days = a.get("days") or 30
        actions: list[dict[str, Any]] = []
        sections: dict[str, Any] = {}
        skipped: list[str] = []

        try:
            h = HealthCheck(self.ads, grt, acct, days).run()
            sections["health"] = {"score": h["health_score"], "summary": h["summary"], "issue_count": h["issue_count"]}
            for i in h["issues"]:
                act = {"priority": i["severity"], "type": i["area"], "source": "Google Ads health check",
                       "finding": i["finding"], "action": i.get("suggested_fix") or ""}
                if i.get("fix_with"):
                    act["fix_with"] = i["fix_with"]
                actions.append(act)
        except Exception as e:  # noqa: BLE001
            skipped.append(f"health check: {str(e)[:200]}")

        paid_keywords: list[dict[str, Any]] = []
        try:
            p = PositionAnalysis(self.ads, grt, acct, days, target_cpa=a.get("target_cpa")).run()
            sections["positions"] = {"campaigns": p.get("campaigns", []), "summary": p.get("summary"),
                                     "note": p.get("note")}
            paid_keywords = p.get("keywords", [])
            seen = {x["finding"] for x in actions}
            for f in p.get("actions", []):
                if f["finding"] not in seen:
                    actions.append({**f, "source": "position analysis"})
        except Exception as e:  # noqa: BLE001
            skipped.append(f"position analysis: {str(e)[:200]}")

        if a.get("ga4_property") and self.gi:
            try:
                f = self.gi.funnel(grt, a["ga4_property"], {"funnel": a.get("funnel") or "ecommerce",
                                                            "start_date": f"{days}daysAgo", "end_date": "yesterday"})
                sections["ga4_funnel"] = {"overall": f["overall"], "leaks": f["leaks"][:8], "problems": f["problems"]}
                for prob in f["problems"]:
                    actions.append({"priority": "high", "type": "tracking", "source": "GA4", "finding": prob,
                                    "action": "Fix the event tracking (Tag Manager / developer) before optimising."})
                for s in f["suggested_audiences"][:4]:
                    actions.append({"priority": "high",
                                    "type": "remarketing", "source": "GA4 funnel", "finding": s["leak"],
                                    "action": "Build this audience and remarket to it. " + s["then"],
                                    "fix_with": s["audience"]})
            except Exception as e:  # noqa: BLE001
                skipped.append(f"GA4 funnel: {str(e)[:200]}")
        elif not a.get("ga4_property"):
            skipped.append("GA4: no ga4_property given (ga4_list_properties shows them).")

        if a.get("site") and self.sc:
            try:
                site = self.sc.site(grt, a["site"])
                start, end = gsc_period(max(days, 28), None, None)
                organic = self.sc.query(grt, site, start, end, ["query"], [], "web", 2000)
                sections["search_console"] = {"site": site, "searches": len(organic),
                                               "clicks": sum(r["clicks"] for r in organic)}
                actions += paid_organic_overlap(paid_keywords, organic)
            except Exception as e:  # noqa: BLE001
                skipped.append(f"Search Console: {str(e)[:200]}")
        elif not a.get("site"):
            skipped.append("Search Console: no site given.")

        actions.sort(key=lambda x: PRIORITY.get(x["priority"], 2))
        limit = a.get("max_actions") or 12
        return {
            "account": f"{acct.name} ({pretty_id(acct.customer_id)})", "currency": acct.currency,
            "period_days": days,
            "top_actions": actions[:limit],
            "more_actions": len(actions) - min(len(actions), limit),
            "sections": sections,
            "skipped": skipped,
            "how_to_use": "Present the top actions as a short plan in plain words, most valuable first. Each fix_with "
                          "is a change tool and arguments: calling it only previews; apply with apply_change after the "
                          "person agrees. For details call position_analysis, ga4_funnel_analysis or "
                          "account_health_check.",
        }

    def keywords(self, user: str, grt: str, a: dict[str, Any]) -> dict[str, Any]:
        acct = self.ads.account(user, grt, a["customer_id"])
        seeds = [s for s in (a.get("seed_keywords") or []) if s.strip()][:20]
        days = a.get("days") or 90
        notes: list[str] = []
        kp: list[dict[str, Any]] = []
        if seeds or a.get("page_url"):
            try:
                kp = research.keyword_ideas(self.ads, grt, acct, seeds or None, a.get("page_url"), a.get("location_ids"),
                                            a.get("language_id") or "1000", False, 300)
            except AdsError as e:
                notes.append(f"Keyword Planner skipped: {str(e)[:300]}")
        gsc: list[dict[str, Any]] = []
        if a.get("site") and self.sc:
            try:
                site = self.sc.site(grt, a["site"])
                start, end = gsc_period(days, None, None)
                gsc = self.sc.query(grt, site, start, end, ["query"], [], "web", 1000)
            except AdsError as e:
                notes.append(f"Search Console skipped: {str(e)[:300]}")
        end_d = date.today() - timedelta(days=1)
        period = f"segments.date BETWEEN '{(end_d - timedelta(days=days - 1)).isoformat()}' AND '{end_d.isoformat()}'"
        terms = self.ads.search(grt, acct, (
            "SELECT search_term_view.search_term, search_term_view.status, metrics.clicks, metrics.cost_micros, "
            f"metrics.conversions FROM search_term_view WHERE {period} AND metrics.clicks > 0 "
            "ORDER BY metrics.cost_micros DESC"), 1000)[0]
        existing = {norm(r.get("ad_group_criterion.keyword.text")) for r in self.ads.search(grt, acct, (
            "SELECT ad_group_criterion.keyword.text FROM ad_group_criterion WHERE ad_group_criterion.type = 'KEYWORD' "
            "AND ad_group_criterion.status != 'REMOVED' AND ad_group_criterion.negative = FALSE"), 5000)[0]}
        converting = [t for t in terms if (t.get("metrics.conversions") or 0) > 0]
        cost_conv = [(_m(t.get("metrics.cost_micros")), t.get("metrics.conversions") or 0) for t in terms]
        total_cost, total_conv = sum(c for c, _ in cost_conv), sum(v for _, v in cost_conv)
        cpa = total_cost / total_conv if total_conv else None
        negatives = [{"search_term": t["search_term_view.search_term"], "cost": _m(t.get("metrics.cost_micros")),
                      "clicks": t.get("metrics.clicks")}
                     for t in terms if not t.get("metrics.conversions") and cpa and _m(t.get("metrics.cost_micros")) >= cpa * 0.5
                     and t.get("search_term_view.status") not in ("EXCLUDED", "ADDED_EXCLUDED")][:30]
        ideas = merge_keywords(kp, gsc, converting, existing, seeds)
        new = [i for i in ideas if not i["already_a_keyword"]][: a.get("max_results") or 100]
        if not kp:
            notes.append("No Keyword Planner volumes yet (it needs Basic API access, or give seed_keywords/page_url). "
                         "Ideas come from Search Console and the account's own search terms.")
        return {
            "account": f"{acct.name} ({pretty_id(acct.customer_id)})", "currency": acct.currency,
            "sources_used": {"keyword_planner": len(kp), "search_console": len(gsc), "converting_search_terms": len(converting)},
            "new_keyword_ideas": new,
            "negative_keyword_candidates": negatives,
            "notes": notes,
            "next_step": "Group the best new ideas into ad groups by theme (phrase and exact match), show them to the "
                         "person, then add_keywords or create_search_campaign. Block clearly irrelevant negative "
                         "candidates with add_negative_keywords.",
        }


def register_analyst_tools(mcp: FastMCP, w: Writer, gi: Ga4Insights | None, sc: SearchConsole | None) -> Analyst:
    an = Analyst(w, gi, sc)

    @mcp.tool(annotations=READ_ONLY)
    async def position_analysis(
        customer_id: CID,
        days: Annotated[int, Field(ge=7, le=90, description="How many days of data.")] = 30,
        campaign_id: Annotated[str | None, Field(description="Only this campaign.")] = None,
        target_cpa: Annotated[float | None, Field(description=(
            "The client's target cost per conversion. Default: the account's own average."))] = None,
        max_keywords: Annotated[int, Field(ge=5, le=500, description="Keywords to check, by spend.")] = 50,
    ) -> dict[str, Any]:
        """Technical position check for Search campaigns and keywords: impression share, top of page and absolute top
        rates, how much is lost to budget vs ad rank, and Quality Score. Turns each pattern into a verdict: raise the
        budget, raise or lower bids, loosen a smart bidding target, fix ad/landing page quality, or pause a keyword,
        each with the change tool that would do it (as a preview)."""
        def go(user, grt):
            acct = w.ads.account(user, grt, customer_id)
            return PositionAnalysis(w.ads, grt, acct, days, campaign_id, target_cpa, max_keywords).run()
        return await w.run("position_analysis", customer_id, go)

    @mcp.tool(annotations=READ_ONLY)
    async def auction_insights(
        report_text: Annotated[str, Field(description=(
            "The contents of a Google Ads Auction insights download (.csv), pasted or read from the file the person "
            "uploaded. Google Ads > Campaigns > Insights and reports > Auction insights > download > .csv."))],
    ) -> dict[str, Any]:
        """Read a Google Ads Auction insights report: which competitors show with you, how often they're above you,
        and who is outranking you, with what to do about it. (Google doesn't share this data through its API, so the
        person downloads the report and gives it here.) Use with position_analysis for the full picture."""
        try:
            return read_auction_insights(report_text)
        except AdsError as e:
            raise ValueError(str(e)) from None

    @mcp.tool(annotations=READ_ONLY)
    async def analyst_report(
        customer_id: CID,
        ga4_property: Annotated[str | None, Field(description="The client's GA4 property ID or name (adds the funnel).")] = None,
        site: Annotated[str | None, Field(description="The client's website in Search Console (adds organic data).")] = None,
        funnel: Annotated[Literal["ecommerce", "lead"], Field(description="Shop or lead-generation business.")] = "ecommerce",
        days: Annotated[int, Field(ge=7, le=90)] = 30,
        target_cpa: Annotated[float | None, Field(description="Client's target cost per conversion, if known.")] = None,
        max_actions: Annotated[int, Field(ge=3, le=40)] = 12,
    ) -> dict[str, Any]:
        """The 'what should we do next' report: joins the Google Ads health check, position analysis (top of page,
        budget vs rank), the GA4 funnel (e.g. organic visitors who add to cart but don't buy, with the audience to
        build) and Search Console (paid vs organic overlap, new keyword ideas). Returns the top actions ranked by
        priority, each with the tool that would make it."""
        a = dict(customer_id=customer_id, ga4_property=ga4_property, site=site, funnel=funnel, days=days,
                 target_cpa=target_cpa, max_actions=max_actions)
        return await w.run("analyst_report", customer_id, lambda user, grt: an.report(user, grt, a))

    @mcp.tool(annotations=READ_ONLY)
    async def keyword_research(
        customer_id: CID,
        seed_keywords: Annotated[list[str] | None, Field(description="Up to 20 starting keywords.")] = None,
        site: Annotated[str | None, Field(description="Client website in Search Console: adds the real searches.")] = None,
        page_url: Annotated[str | None, Field(description="A page for Keyword Planner to pull ideas from.")] = None,
        location_ids: Annotated[list[str] | None, Field(description="Location IDs from find_locations.")] = None,
        language_id: str = "1000",
        days: Annotated[int, Field(ge=7, le=480)] = 90,
        max_results: Annotated[int, Field(ge=10, le=500)] = 100,
    ) -> dict[str, Any]:
        """Keyword research from every free source at once: Google Keyword Planner (volumes and top-of-page bids, once
        Basic API access is on), Search Console (real searches that find the site) and the account's own search terms
        that converted. Merges and scores them, marks what's already a keyword, and lists negative keyword candidates."""
        a = dict(customer_id=customer_id, seed_keywords=seed_keywords, site=site, page_url=page_url,
                 location_ids=location_ids, language_id=language_id, days=days, max_results=max_results)
        return await w.run("keyword_research", customer_id, lambda user, grt: an.keywords(user, grt, a))

    return an
