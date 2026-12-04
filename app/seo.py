"""Zyppia SEO, phase 1 (read only): Search Console and GA4 analysis, on-page audits and a ranked action plan.

Builds on SearchConsole (search_console.py) and Analytics (analytics.py), which the Ads connector also uses,
and on seo_crawl.py for reading websites. Every number comes from Google or the live site; estimates (such as
extra clicks from a better position) are labelled as estimates.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from pydantic import Field

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .ads import AdsError
from .analytics import Analytics, report_rows
from .config import Settings
from .search_console import SearchConsole, _host, period
from . import seo_crawl
from .writes import Writer

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)

# Rough click-through rate by Google position (organic, desktop + mobile blended). Used only to estimate the
# extra clicks a better position could bring, and always labelled as an estimate.
CTR_CURVE = {1: 0.28, 2: 0.15, 3: 0.10, 4: 0.07, 5: 0.05, 6: 0.04, 7: 0.03, 8: 0.025, 9: 0.02, 10: 0.018}
AI_SOURCES = (r".*(chatgpt|openai|perplexity|gemini\.google|bard\.google|copilot|claude\.ai|you\.com|phind|"
              r"meta\.ai|deepseek|grok|mistral).*")
AI_NAMES = [("chatgpt", "ChatGPT"), ("openai", "ChatGPT"), ("perplexity", "Perplexity"), ("gemini", "Gemini"),
            ("bard", "Gemini"), ("copilot", "Copilot"), ("claude", "Claude"), ("deepseek", "DeepSeek"),
            ("grok", "Grok"), ("meta.ai", "Meta AI"), ("you.com", "You.com"), ("phind", "Phind"),
            ("mistral", "Mistral")]
EFFORT_POINTS = {"low": 1, "medium": 2, "high": 4}


def expected_ctr(position: float) -> float:
    if position <= 0:
        return 0.0
    p = max(1, round(position))
    return CTR_CURVE.get(p, 0.01 if p <= 20 else 0.003)


def path_of(url: str) -> str:
    u = urlparse(url)
    return (u.path or "/").rstrip("/") or "/"


def ai_name(source: str) -> str:
    s = (source or "").lower()
    return next((name for key, name in AI_NAMES if key in s), source)


class Seo:
    def __init__(self, settings: Settings, sc: SearchConsole, ga: Analytics):
        self.settings, self.sc, self.ga = settings, sc, ga

    # ------------------------------------------------------------- sites

    def sites(self, grt: str) -> dict[str, Any]:
        gsc = [s for s in self.sc.sites(grt) if s["access"] != "siteUnverifiedUser"]
        try:
            props = [p for a in self.ga.accounts(grt) for p in a["properties"]]
        except AdsError as e:
            props, ga_note = [], str(e)
        else:
            ga_note = None

        def streams(p):
            try:
                return p, [((s.get("webStreamData") or {}).get("defaultUri") or "",
                            (s.get("webStreamData") or {}).get("measurementId")) for s in
                           self.ga.streams(grt, p["property_id"]) if s.get("type") == "WEB_DATA_STREAM"]
            except AdsError:
                return p, []

        with ThreadPoolExecutor(max_workers=8) as pool:
            ga_streams = list(pool.map(streams, props[:60]))
        out, matched = [], set()
        for s in gsc:
            host = _host(s["site"])
            ga4 = []
            for p, ss in ga_streams:
                for uri, mid in ss:
                    if uri and _host(uri) == host:
                        ga4.append({"property_id": p["property_id"], "name": p["name"], "measurement_id": mid})
                        matched.add(p["property_id"])
            out.append({"site": s["site"], "search_console_access": s["access"], "ga4": ga4})
        res: dict[str, Any] = {
            "sites": out,
            "ga4_properties_without_search_console": [
                {"property_id": p["property_id"], "name": p["name"], "websites": [u for u, _ in ss]}
                for p, ss in ga_streams if p["property_id"] not in matched],
            "tip": "Use the site and its GA4 property_id together in ga4_page_value and seo_action_plan.",
        }
        if ga_note:
            res["ga4_note"] = ga_note
        if len(props) > 60:
            res["note"] = f"Matched the first 60 of {len(props)} GA4 properties."
        return res

    # ------------------------------------------------------------- Search Console analysis

    def _rows(self, grt, site, start, end, dims, filters=None, limit=25000):
        return self.sc.query(grt, site, start, end, dims, filters or [], "web", limit)

    def trends(self, grt: str, ref: str, by: str, days: int, compare: str, min_impressions: int,
               max_rows: int) -> dict[str, Any]:
        site = self.sc.site(grt, ref)
        start, end = period(days, None, None)
        if compare == "year":
            pstart, pend = start - timedelta(days=364), end - timedelta(days=364)
        else:
            pstart, pend = start - timedelta(days=days), start - timedelta(days=1)
        now = {r[by]: r for r in self._rows(grt, site, start, end, [by])}
        before = {r[by]: r for r in self._rows(grt, site, pstart, pend, [by])}
        rows = []
        for key in set(now) | set(before):
            n, b = now.get(key), before.get(key)
            imp_n, imp_b = (n or {}).get("impressions", 0), (b or {}).get("impressions", 0)
            if max(imp_n, imp_b) < min_impressions:
                continue
            rows.append({by: key, "impressions": imp_n, "impressions_before": imp_b,
                         "impressions_change": imp_n - imp_b, "clicks": (n or {}).get("clicks", 0),
                         "clicks_before": (b or {}).get("clicks", 0),
                         "clicks_change": (n or {}).get("clicks", 0) - (b or {}).get("clicks", 0),
                         "position": (n or {}).get("position"), "position_before": (b or {}).get("position")})

        def tot(d, k):
            return sum(r[k] for r in d.values())

        return {
            "site": site, "period": f"{start} to {end}", "compared_with": f"{pstart} to {pend}", "by": by,
            "totals": {"clicks": tot(now, "clicks"), "clicks_before": tot(before, "clicks"),
                       "impressions": tot(now, "impressions"), "impressions_before": tot(before, "impressions")},
            "gaining_impressions": sorted([r for r in rows if r["impressions_change"] > 0 and r["impressions_before"]],
                                          key=lambda r: -r["impressions_change"])[:max_rows],
            "new": sorted([r for r in rows if not r["impressions_before"]], key=lambda r: -r["impressions"])[:max_rows],
            "losing_clicks": sorted([r for r in rows if r["clicks_change"] < 0],
                                    key=lambda r: r["clicks_change"])[:max_rows],
            "lost": sorted([r for r in rows if not r["impressions"]], key=lambda r: -r["impressions_before"])[:max_rows],
            "note": "Rows below min_impressions are left out. Search Console data ends 3 days ago.",
        }

    def striking_distance(self, grt: str, ref: str, days: int, min_impressions: int, min_position: float,
                          max_position: float, page_contains: str | None, max_rows: int) -> dict[str, Any]:
        site = self.sc.site(grt, ref)
        start, end = period(days, None, None)
        filters = [{"dimension": "page", "operator": "contains", "expression": page_contains}] if page_contains else []
        rows = []
        for r in self._rows(grt, site, start, end, ["query", "page"], filters):
            if r["impressions"] < min_impressions or not (min_position <= r["position"] <= max_position):
                continue
            target = 3 if r["position"] > 3 else 1
            gain = max(0, round(r["impressions"] * (expected_ctr(target) - r["ctr"])))
            rows.append({**r, "estimated_extra_clicks_at_position_" + str(target): gain, "_gain": gain})
        rows.sort(key=lambda r: -r["_gain"])
        for r in rows:
            r.pop("_gain")
        return {"site": site, "period": f"{start} to {end}", "count": len(rows), "rows": rows[:max_rows],
                "how_to_use": ("These searches already show the page on page 1-2. Improve that page for the search "
                               "(title, H1, a section answering it, internal links with that anchor) before writing "
                               "anything new. Extra clicks are estimates from typical click rates by position.")}

    def cannibalisation(self, grt: str, ref: str, days: int, min_impressions: int, max_rows: int) -> dict[str, Any]:
        site = self.sc.site(grt, ref)
        start, end = period(days, None, None)
        by_query: dict[str, list[dict[str, Any]]] = {}
        for r in self._rows(grt, site, start, end, ["query", "page"]):
            by_query.setdefault(r["query"], []).append(r)
        out = []
        for q, rows in by_query.items():
            total = sum(r["impressions"] for r in rows)
            if total < min_impressions:
                continue
            strong = [r for r in rows if r["impressions"] >= 0.1 * total and r["impressions"] >= 5]
            if len(strong) < 2:
                continue
            strong.sort(key=lambda r: (-r["clicks"], r["position"]))
            out.append({"query": q, "impressions": total, "pages": [
                {"page": r["page"], "clicks": r["clicks"], "impressions": r["impressions"], "position": r["position"]}
                for r in strong[:5]], "keep_as_main": strong[0]["page"]})
        out.sort(key=lambda x: -x["impressions"])
        return {"site": site, "period": f"{start} to {end}", "count": len(out), "queries": out[:max_rows],
                "how_to_fix": ("Pick the main page (keep_as_main is the one with the most clicks). Make the others "
                               "clearly about something else, or merge them into the main page with a 301 redirect, "
                               "and link from them to the main page using the search as anchor text.")}

    def index_audit(self, grt: str, ref: str, urls: list[str] | None, max_urls: int,
                    sitemap_url: str | None) -> dict[str, Any]:
        site = self.sc.site(grt, ref)
        sources: dict[str, str] = {}
        sm_urls: list[str] = []
        if not urls:
            maps = [sitemap_url] if sitemap_url else [s["sitemap"] for s in self.sc.sitemaps(grt, site)["sitemaps"]]
            if maps:
                sm_urls, _ = seo_crawl.sitemap_urls(maps)
            start, end = period(90, None, None)
            top = self._rows(grt, site, start, end, ["page"], limit=1000)
            shown = {seo_crawl.norm(r["page"]) for r in top if r["impressions"] > 0}
            for r in sorted(top, key=lambda r: -r["clicks"])[: max_urls // 2]:
                sources.setdefault(seo_crawl.norm(r["page"]), "top page")
            for u in sm_urls:
                if len(sources) >= max_urls:
                    break
                sources.setdefault(u, "sitemap")
            no_impressions = [u for u in sm_urls if u not in shown]
        else:
            sources = {u.strip(): "given" for u in urls[:max_urls] if u.strip()}
            no_impressions = []
        targets = list(sources)[:max_urls]

        def one(u):
            try:
                return self.sc.inspect(grt, site, u)
            except AdsError as e:
                return {"url": u, "error": str(e)}

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(one, targets))
        groups: dict[str, list[str]] = {}
        problems = []
        stale = (date.today() - timedelta(days=90)).isoformat()
        for r in results:
            if r.get("error"):
                groups.setdefault("could not inspect", []).append(r["url"])
                continue
            groups.setdefault(r.get("coverage") or "unknown", []).append(r["url"])
            why = []
            if r.get("verdict") != "PASS":
                why.append(f"not indexed: {r.get('coverage')}")
            if r.get("robots_txt") == "DISALLOWED":
                why.append("blocked by robots.txt")
            if r.get("indexing_allowed") not in (None, "INDEXING_ALLOWED"):
                why.append(f"indexing not allowed ({r.get('indexing_allowed')})")
            gc, uc = r.get("google_canonical"), r.get("your_canonical")
            if gc and uc and gc.rstrip("/") != uc.rstrip("/"):
                why.append(f"Google chose a different canonical: {gc}")
            if r.get("last_crawl") and r["last_crawl"][:10] < stale:
                why.append(f"not crawled since {r['last_crawl'][:10]}")
            if why:
                problems.append({"url": r["url"], "found_via": sources.get(r["url"]), "problems": why,
                                 "details_link": r.get("details_link")})
        out: dict[str, Any] = {
            "site": site, "inspected": len(results),
            "by_status": {k: {"count": len(v), "examples": v[:5]} for k, v in
                          sorted(groups.items(), key=lambda kv: -len(kv[1]))},
            "problems": problems,
            "quota_note": ("URL inspection is limited by Google to about 2,000 checks per site per day, so this "
                           "checks a sample: top pages first, then sitemap pages. Run again with other urls to "
                           "cover more."),
        }
        if sm_urls:
            out["sitemap_pages"] = len(sm_urls)
            out["sitemap_pages_with_no_impressions_90_days"] = {"count": len(no_impressions),
                                                                "examples": no_impressions[:15]}
        return out

    # ------------------------------------------------------------- GA4

    def _ga(self, grt, pid, body) -> list[dict[str, Any]]:
        return report_rows(self.ga.apis.call(grt, "ga_data", "POST", f"v1beta/properties/{pid}:runReport", body=body))

    def organic_pages(self, grt: str, ref: str, days: int, compare_previous: bool, limit: int) -> dict[str, Any]:
        pid = self.ga.property_id(grt, ref)
        mets = ["sessions", "engagedSessions", "engagementRate", "keyEvents", "totalRevenue"]
        organic = {"filter": {"fieldName": "sessionDefaultChannelGroup",
                              "stringFilter": {"matchType": "EXACT", "value": "Organic Search"}}}

        def run(s, e):
            return self._ga(grt, pid, {"dateRanges": [{"startDate": s, "endDate": e}],
                                       "dimensions": [{"name": "landingPage"}], "metrics": [{"name": m} for m in mets],
                                       "dimensionFilter": organic, "limit": 5000,
                                       "orderBys": [{"metric": {"metricName": "sessions"}, "desc": True}]})

        rows = run(f"{days}daysAgo", "yesterday")
        channels = self._ga(grt, pid, {"dateRanges": [{"startDate": f"{days}daysAgo", "endDate": "yesterday"}],
                                       "dimensions": [{"name": "sessionDefaultChannelGroup"}],
                                       "metrics": [{"name": "sessions"}, {"name": "keyEvents"}]})
        total = sum(c["sessions"] for c in channels) or 1
        org = next((c for c in channels if c["sessionDefaultChannelGroup"] == "Organic Search"), {"sessions": 0, "keyEvents": 0})
        out: dict[str, Any] = {
            "property_id": pid, "period": f"last {days} days",
            "organic_share_of_sessions": round(org["sessions"] / total, 3),
            "organic_sessions": org["sessions"], "organic_key_events": org["keyEvents"],
            "channels": channels,
        }
        if compare_previous:
            before = {r["landingPage"]: r for r in run(f"{2 * days}daysAgo", f"{days + 1}daysAgo")}
            for r in rows:
                b = before.get(r["landingPage"], {})
                r["sessions_before"] = b.get("sessions", 0)
                r["sessions_change"] = r["sessions"] - r["sessions_before"]
            out["declining_pages"] = sorted([r for r in rows if r["sessions_change"] < 0],
                                            key=lambda r: r["sessions_change"])[:15]
        out["pages"] = rows[:limit]
        out["converting_pages"] = sorted([r for r in rows if r["keyEvents"]], key=lambda r: -r["keyEvents"])[:15]
        return out

    def ai_referrals(self, grt: str, ref: str, days: int, limit: int) -> dict[str, Any]:
        pid = self.ga.property_id(grt, ref)
        flt = {"filter": {"fieldName": "sessionSource", "stringFilter": {"matchType": "FULL_REGEXP", "value": AI_SOURCES,
                                                                         "caseSensitive": False}}}
        rng = [{"startDate": f"{days}daysAgo", "endDate": "yesterday"}]
        pages = self._ga(grt, pid, {"dateRanges": rng, "dimensions": [{"name": "sessionSource"}, {"name": "landingPage"}],
                                    "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}, {"name": "keyEvents"}],
                                    "dimensionFilter": flt, "limit": 1000,
                                    "orderBys": [{"metric": {"metricName": "sessions"}, "desc": True}]})
        months = self._ga(grt, pid, {"dateRanges": rng, "dimensions": [{"name": "yearMonth"}, {"name": "sessionSource"}],
                                     "metrics": [{"name": "sessions"}], "dimensionFilter": flt, "limit": 1000})
        all_sessions = self._ga(grt, pid, {"dateRanges": rng, "metrics": [{"name": "sessions"}]})
        by_ai: dict[str, dict[str, int]] = {}
        for r in pages:
            a = by_ai.setdefault(ai_name(r["sessionSource"]), {"sessions": 0, "engaged_sessions": 0, "key_events": 0})
            a["sessions"] += r["sessions"]
            a["engaged_sessions"] += r["engagedSessions"]
            a["key_events"] += r["keyEvents"]
        trend: dict[str, dict[str, int]] = {}
        for r in months:
            m = trend.setdefault(r["yearMonth"], {})
            name = ai_name(r["sessionSource"])
            m[name] = m.get(name, 0) + r["sessions"]
        total = sum(a["sessions"] for a in by_ai.values())
        site_total = (all_sessions[0]["sessions"] if all_sessions else 0) or 1
        return {
            "property_id": pid, "period": f"last {days} days",
            "ai_sessions": total, "share_of_all_sessions": round(total / site_total, 4),
            "by_assistant": dict(sorted(by_ai.items(), key=lambda kv: -kv[1]["sessions"])),
            "by_month": dict(sorted(trend.items())),
            "top_landing_pages": [{"assistant": ai_name(r["sessionSource"]), "page": r["landingPage"],
                                   "sessions": r["sessions"], "key_events": r["keyEvents"]} for r in pages[:limit]],
            "note": ("Counts visits where the AI assistant passed itself as the source. Many AI visits arrive with no "
                     "referrer and show as Direct, so treat this as the minimum. Google AI Overviews and AI Mode "
                     "clicks count as Organic Search, not here."),
        }

    def page_value(self, grt: str, ref: str, prop: str, days: int, limit: int) -> dict[str, Any]:
        site = self.sc.site(grt, ref)
        start, end = period(days, None, None)
        gsc = self._rows(grt, site, start, end, ["page"], limit=5000)
        ga = self.organic_pages(grt, prop, days, False, 5000)
        by_path = {}
        for r in ga["pages"]:
            by_path[path_of(r["landingPage"] or "/")] = r
        rows = []
        for g in gsc:
            a = by_path.get(path_of(g["page"]), {})
            sessions, conv = a.get("sessions", 0), a.get("keyEvents", 0)
            rows.append({"page": g["page"], "clicks": g["clicks"], "impressions": g["impressions"], "ctr": g["ctr"],
                         "position": g["position"], "organic_sessions": sessions, "key_events": conv,
                         "revenue": a.get("totalRevenue", 0),
                         "conversion_rate": round(conv / sessions, 4) if sessions else 0})
        converting = [r for r in rows if r["key_events"]]
        avg_cr = (sum(r["key_events"] for r in converting) / max(1, sum(r["organic_sessions"] for r in converting))) if converting else 0
        upside = []
        for r in rows:
            if r["impressions"] >= 100 and r["conversion_rate"] >= avg_cr and r["key_events"] and r["position"] > 3:
                extra = max(0, r["impressions"] * (expected_ctr(3) - r["ctr"]))
                r["estimated_extra_key_events_at_position_3"] = round(extra * r["conversion_rate"], 1)
                upside.append(r)
        upside.sort(key=lambda r: -r["estimated_extra_key_events_at_position_3"])
        return {"site": site, "property_id": ga["property_id"], "period": f"about the last {days} days",
                "site_conversion_rate_organic": round(avg_cr, 4),
                "money_pages_to_push": upside[:20],
                "pages": sorted(rows, key=lambda r: (-r["key_events"], -r["clicks"]))[:limit],
                "note": ("Pages are joined by path. GA4 counts sessions by landing page, Search Console counts clicks, "
                         "so the two never match exactly.")}

    # ------------------------------------------------------------- on-page

    def page_audit(self, grt: str, url: str, target_query: str | None, ref: str | None) -> dict[str, Any]:
        ranking = None
        if ref:
            site = self.sc.site(grt, ref)
            start, end = period(28, None, None)
            u = seo_crawl.norm(url)
            flt = [{"dimension": "page", "operator": "equals", "expression": url}]
            ranking = self._rows(grt, site, start, end, ["query"], flt, limit=200)
            if not ranking and u != url:
                ranking = self._rows(grt, site, start, end, ["query"],
                                     [{"dimension": "page", "operator": "equals", "expression": u}], limit=200)
            ranking = sorted(ranking, key=lambda r: -r["impressions"])
        return seo_crawl.audit_page(url, target_query, ranking)

    # ------------------------------------------------------------- the plan

    def action_plan(self, grt: str, ref: str, prop: str | None, days: int, crawl_pages: int,
                    max_actions: int) -> dict[str, Any]:
        site = self.sc.site(grt, ref)
        actions: list[dict[str, Any]] = []
        notes: list[str] = []

        def add(kind, target, why, how, effort, impact, tool, extra=None):
            actions.append({"type": kind, "target": target, "why": why, "how": how, "effort": effort,
                            "impact_points": round(impact, 1), "go_deeper": tool, **(extra or {})})

        sd = self.striking_distance(grt, site, days, 30, 4, 20, None, 200)["rows"]
        by_page: dict[str, list[dict[str, Any]]] = {}
        for r in sd:
            by_page.setdefault(r["page"], []).append(r)
        for page, rows in by_page.items():
            gain = sum(next(v for k, v in r.items() if k.startswith("estimated_extra_clicks")) for r in rows)
            if gain < 5:
                continue
            qs = ", ".join(f"'{r['query']}' (pos {r['position']})" for r in rows[:4])
            add("improve_page", page, f"Shows on page 1-2 for {len(rows)} searches: {qs}.",
                "Work the top searches into the title, H1 and a section that answers them; add 2-3 internal links "
                "to this page using those words.", "low", gain, "page_audit",
                {"estimated_extra_clicks_per_period": gain})
        start, end = period(days, None, None)
        pages = self._rows(grt, site, start, end, ["page"], limit=5000)
        for r in pages:
            if r["impressions"] < 300 or r["position"] > 10:
                continue
            exp = expected_ctr(r["position"])
            if r["ctr"] < 0.5 * exp:
                gain = r["impressions"] * (exp - r["ctr"])
                add("rewrite_title", r["page"],
                    f"{r['impressions']} impressions at position {r['position']} but only {r['ctr'] * 100:.1f}% click "
                    f"(about {exp * 100:.0f}% is typical).",
                    "Rewrite the title and meta description to match what searchers want: the main term, a clear "
                    "benefit, a number or price, the location.", "low", gain, "page_audit",
                    {"estimated_extra_clicks_per_period": round(gain)})
        tr = self.trends(grt, site, "page", max(days, 28), "previous", 50, 50)
        for r in tr["losing_clicks"][:15]:
            if r["clicks_change"] > -10:
                continue
            reason = ("position dropped from %s to %s" % (r["position_before"], r["position"])
                      if r["position"] and r["position_before"] and r["position"] > r["position_before"] + 1
                      else "fewer impressions (less demand or lost searches)")
            add("refresh_decaying_page", r["page"], f"Clicks fell {r['clicks_before']} -> {r['clicks']}: {reason}.",
                "Update the content (facts, dates, prices), answer newer questions, compare with the pages now ahead "
                "of it, and re-link to it from recent posts.", "medium", -r["clicks_change"], "gsc_trends")
        for r in tr["gaining_impressions"][:30]:
            if r["impressions_change"] < 200 or (r["position"] or 99) <= 5:
                continue
            add("ride_rising_page", r["page"],
                f"Impressions up {r['impressions_before']} -> {r['impressions']} (position {r['position']}).",
                "Google is testing this page for more searches. Strengthen it now: expand the content, add FAQs and "
                "internal links.", "low", r["impressions_change"] * 0.02, "gsc_trends")
        can = self.cannibalisation(grt, site, 90, 100, 20)["queries"]
        for c in can[:10]:
            add("fix_cannibalisation", c["query"],
                f"{len(c['pages'])} pages compete for '{c['query']}' ({c['impressions']} impressions in 90 days).",
                f"Make {c['keep_as_main']} the one page for it: merge or re-focus the others and link them to it.",
                "medium", c["impressions"] * 0.01, "gsc_cannibalisation")
        if crawl_pages:
            try:
                home = site.removeprefix("sc-domain:")
                crawl = seo_crawl.crawl(home if home.startswith("http") else "https://" + home, crawl_pages)
            except AdsError as e:
                notes.append(f"Site crawl skipped: {e}")
            else:
                weight = {"high": 40, "medium": 15, "low": 4}
                for i in crawl["issues"]:
                    if i["issue"] in ("images_missing_alt", "missing_canonical"):
                        continue
                    add("technical_fix", i["issue"], f"{i['what']}: {i['pages_affected']} page(s).", i["fix"],
                        "low" if i["severity"] != "high" else "medium",
                        weight[i["severity"]] * min(i["pages_affected"], 10) / 5, "site_crawl",
                        {"examples": i["examples"][:3]})
                if crawl["robots"]["blocked_crawlers"]:
                    blocked = [b for b in crawl["robots"]["blocked_crawlers"] if b in ("OAI-SearchBot", "Bingbot",
                                                                                         "PerplexityBot", "Googlebot")]
                    if blocked:
                        add("unblock_crawlers", "robots.txt", f"robots.txt blocks {', '.join(blocked)}.",
                            "Allow these bots unless there's a reason not to: they decide whether the site can appear "
                            "in Google, Bing, ChatGPT search and Perplexity answers.", "low", 60, "site_crawl")
                notes.append(f"Crawled {crawl['pages_crawled']} pages.")
        if prop:
            try:
                pv = self.page_value(grt, site, prop, days, 50)
            except AdsError as e:
                notes.append(f"GA4 not used: {e}")
            else:
                money = {seo_crawl.norm(r["page"]): r for r in pv["money_pages_to_push"]}
                for a in actions:
                    m = money.get(seo_crawl.norm(str(a["target"])))
                    if m:
                        a["impact_points"] = round(a["impact_points"] * 2, 1)
                        a["why"] += f" It converts well ({m['key_events']} key events from {m['organic_sessions']} visits)."
                notes.append("Pages that convert in GA4 were weighted up.")
        for a in actions:
            a["priority_score"] = round(a["impact_points"] / EFFORT_POINTS[a["effort"]], 1)
        actions.sort(key=lambda a: -a["priority_score"])
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for a in actions:  # one row per page and kind
            merged.setdefault((a["type"], str(a["target"])), a)
        ranked = list(merged.values())[:max_actions]
        for i, a in enumerate(ranked, 1):
            a["rank"] = i
        counts: dict[str, int] = {}
        for a in ranked:
            counts[a["type"]] = counts.get(a["type"], 0) + 1
        return {
            "site": site, "period": f"{start} to {end}",
            "summary": counts,
            "actions": ranked,
            "notes": notes + [
                "priority_score = expected impact / effort. Click gains are estimates from typical click rates by "
                "position, not promises.",
                "Not in this plan yet (later phases): new content ideas from competitors, backlinks, AI answer "
                "visibility checks and Google update tracking.",
            ],
        }


Site = Annotated[str, Field(description="The website, e.g. example.com, https://www.example.com/ or sc-domain:example.com.")]
Property = Annotated[str, Field(description="GA4 property ID (a number) or its exact name. seo_list_sites shows them.")]


def register_seo_tools(mcp: FastMCP, w: Writer, settings: Settings, sc: SearchConsole, ga: Analytics) -> Seo:
    seo = Seo(settings, sc, ga)

    @mcp.tool(annotations=READ_ONLY)
    async def seo_list_sites() -> dict[str, Any]:
        """Every website your Google login can see in Search Console, matched with its GA4 property (by the web
        stream's address). Start here to find the site and property_id for the other tools."""
        return await w.run("seo_list_sites", None, lambda user, grt: seo.sites(grt))

    @mcp.tool(annotations=READ_ONLY)
    async def gsc_trends(
        site: Site,
        by: Literal["query", "page"] = "query",
        days: Annotated[int, Field(ge=7, le=240, description="Length of each period (ending 3 days ago).")] = 28,
        compare: Annotated[Literal["previous", "year"], Field(
            description="previous = the period just before; year = the same days a year earlier (removes seasonality).")] = "previous",
        min_impressions: Annotated[int, Field(ge=0)] = 20,
        max_rows: Annotated[int, Field(ge=5, le=500)] = 50,
    ) -> dict[str, Any]:
        """Which searches (or pages) are gaining impressions, which are new, which are losing clicks and which have
        disappeared, comparing two periods from Search Console."""
        return await w.run("gsc_trends", None, lambda user, grt: seo.trends(grt, site, by, days, compare,
                                                                              min_impressions, max_rows))

    @mcp.tool(annotations=READ_ONLY)
    async def gsc_striking_distance(
        site: Site,
        days: Annotated[int, Field(ge=7, le=480)] = 28,
        min_impressions: Annotated[int, Field(ge=1)] = 30,
        min_position: Annotated[float, Field(ge=1, le=100)] = 4,
        max_position: Annotated[float, Field(ge=1, le=100)] = 20,
        page_contains: Annotated[str | None, Field(description="Only pages whose address contains this.")] = None,
        max_rows: Annotated[int, Field(ge=5, le=1000)] = 100,
    ) -> dict[str, Any]:
        """The quickest SEO wins: searches where a page already ranks at positions 4-20 with real impressions, with
        an estimate of the extra clicks from reaching the top 3."""
        return await w.run("gsc_striking_distance", None, lambda user, grt: seo.striking_distance(
            grt, site, days, min_impressions, min_position, max_position, page_contains, max_rows))

    @mcp.tool(annotations=READ_ONLY)
    async def gsc_cannibalisation(
        site: Site,
        days: Annotated[int, Field(ge=28, le=480)] = 90,
        min_impressions: Annotated[int, Field(ge=10)] = 50,
        max_rows: Annotated[int, Field(ge=5, le=500)] = 50,
    ) -> dict[str, Any]:
        """Searches where two or more of the site's own pages compete (each getting a real share of impressions),
        with the page to keep as the main one."""
        return await w.run("gsc_cannibalisation", None, lambda user, grt: seo.cannibalisation(
            grt, site, days, min_impressions, max_rows))

    @mcp.tool(annotations=READ_ONLY)
    async def gsc_index_audit(
        site: Site,
        urls: Annotated[list[str] | None, Field(description="Pages to check. Empty = top pages + sitemap pages.")] = None,
        max_urls: Annotated[int, Field(ge=1, le=200, description="How many pages to inspect (Google allows about 2,000 a day per site).")] = 50,
        sitemap_url: Annotated[str | None, Field(description="A sitemap to read instead of the ones in Search Console.")] = None,
    ) -> dict[str, Any]:
        """Index coverage for a sample of pages (Search Console's Pages report isn't in Google's API, so this rebuilds
        it with URL inspection): indexed or not and why, canonical conflicts, robots blocks, pages not crawled in 90
        days, and sitemap pages with no impressions."""
        return await w.run("gsc_index_audit", None, lambda user, grt: seo.index_audit(grt, site, urls, max_urls,
                                                                                        sitemap_url))

    @mcp.tool(annotations=READ_ONLY)
    async def ga4_seo_report(
        property: Property,
        days: Annotated[int, Field(ge=7, le=365)] = 28,
        compare_previous: bool = True,
        limit: Annotated[int, Field(ge=5, le=1000)] = 100,
    ) -> dict[str, Any]:
        """Organic Search in GA4: its share of all visits, landing pages with sessions, engagement, key events and
        revenue, pages that convert, and pages losing organic visits."""
        return await w.run("ga4_seo_report", None, lambda user, grt: seo.organic_pages(grt, property, days,
                                                                                         compare_previous, limit))

    @mcp.tool(annotations=READ_ONLY)
    async def ga4_ai_referrals(
        property: Property,
        days: Annotated[int, Field(ge=7, le=480)] = 90,
        limit: Annotated[int, Field(ge=5, le=500)] = 50,
    ) -> dict[str, Any]:
        """Visits from AI assistants (ChatGPT, Perplexity, Gemini, Copilot, Claude and others) in GA4: by assistant,
        by month, and the pages they land on."""
        return await w.run("ga4_ai_referrals", None, lambda user, grt: seo.ai_referrals(grt, property, days, limit))

    @mcp.tool(annotations=READ_ONLY)
    async def ga4_page_value(
        site: Site,
        property: Property,
        days: Annotated[int, Field(ge=7, le=365)] = 28,
        limit: Annotated[int, Field(ge=5, le=1000)] = 100,
    ) -> dict[str, Any]:
        """Joins Search Console (clicks, impressions, position) with GA4 (organic visits, key events, revenue) per
        page, and lists the money pages where a better ranking would bring the most conversions."""
        return await w.run("ga4_page_value", None, lambda user, grt: seo.page_value(grt, site, property, days, limit))

    @mcp.tool(annotations=READ_ONLY)
    async def site_crawl(
        url: Annotated[str, Field(description="Where to start, usually the home page, https://...")],
        max_pages: Annotated[int, Field(ge=1, le=300)] = 50,
        use_sitemap: Annotated[bool, Field(description="Also crawl the pages listed in the sitemap.")] = True,
    ) -> dict[str, Any]:
        """Crawl any website like a search engine (it respects robots.txt) and list on-page SEO problems ranked by
        severity: broken pages and links, noindex, titles, descriptions, H1s, thin pages, canonicals, redirects,
        weak internal linking, sitemap gaps, schema, speed. Also shows which search and AI crawlers robots.txt
        allows, and whether llms.txt exists. Works on WordPress or any other CMS."""
        return await w.run("site_crawl", None, lambda user, grt: seo_crawl.crawl(url, max_pages, use_sitemap))

    @mcp.tool(annotations=READ_ONLY)
    async def page_audit(
        url: Annotated[str, Field(description="The page, https://...")],
        target_query: Annotated[str | None, Field(description="The search this page should rank for.")] = None,
        site: Annotated[str | None, Field(description="Its Search Console site, to add the searches it already shows for.")] = None,
    ) -> dict[str, Any]:
        """Deep on-page check of one page: a 0-100 score, what to fix (title, H1, depth, structure, internal links,
        schema, answer-first opening and FAQs for AI answers), and with site: the searches Google already shows it
        for that the page doesn't cover yet."""
        return await w.run("page_audit", None, lambda user, grt: seo.page_audit(grt, url, target_query, site))

    @mcp.tool(annotations=READ_ONLY)
    async def cwv_report(
        url: Annotated[str, Field(description="The page, https://...")],
        strategy: Literal["mobile", "desktop"] = "mobile",
    ) -> dict[str, Any]:
        """Core Web Vitals and speed from Google PageSpeed Insights: real-user LCP, INP and CLS (page and whole
        site, when Chrome has enough data), the lab score and the fixes that save the most time."""
        return await w.run("cwv_report", None, lambda user, grt: seo_crawl.pagespeed(url, strategy,
                                                                                       settings.pagespeed_api_key))

    @mcp.tool(annotations=READ_ONLY)
    async def seo_action_plan(
        site: Site,
        property: Annotated[str | None, Field(description="Its GA4 property, to weight pages that convert.")] = None,
        days: Annotated[int, Field(ge=14, le=180)] = 28,
        crawl_pages: Annotated[int, Field(ge=0, le=150, description="Pages to crawl for technical issues (0 = skip).")] = 30,
        max_actions: Annotated[int, Field(ge=5, le=100)] = 25,
    ) -> dict[str, Any]:
        """The ranked SEO to-do list for a site: pages to improve for searches they nearly rank for, titles to
        rewrite for low click rates, decaying pages to refresh, rising pages to strengthen, cannibalisation to fix
        and technical problems, each with why (the numbers), how, effort and a priority score."""
        return await w.run("seo_action_plan", None, lambda user, grt: seo.action_plan(
            grt, site, property, days, crawl_pages, max_actions))

    return seo
