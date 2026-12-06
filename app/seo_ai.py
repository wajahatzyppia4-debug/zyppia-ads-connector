"""Zyppia SEO phase 4: AI answer visibility, Google updates over a site's traffic, and a 6-12 month forecast.

ai_visibility_check asks AI engines with web search (Gemini with Google Search, ChatGPT, Perplexity) the searches a
site cares about and records whether the site is cited or named. It is a sample, not a ranking: answers change from
one ask to the next. algo_updates puts Google's confirmed ranking updates (Search Status Dashboard) next to the site's
Search Console clicks before and after each one. seo_forecast projects clicks from the site's own trend and season,
with a range, plus what the open quick wins could add. Both are labelled as estimates; nothing here predicts Google.
"""

from __future__ import annotations

import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Callable, Literal
from urllib.parse import urlparse

import httpx
from pydantic import Field

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .ads import AdsError
from .config import Settings
from .search_console import LAG_DAYS, _host
from .seo import Seo
from .seo_links import Search, domain
from .writes import Writer

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
STATUS_FEED = "https://status.search.google.com/incidents.json"
HISTORY_DAYS = 486  # Search Console keeps about 16 months
WINDOW = 28  # days compared before and after an update
MAX_PROMPTS = 10
ENGINES = ("gemini", "chatgpt", "perplexity", "web_search")
UPDATE_WORDS = re.compile(r"\b(core|spam|helpful content|reviews?|discover|link spam|site reputation|page experience)"
                          r"\b.*\bupdate\b|\bupdate\b.*\b(core|spam)\b", re.I)

# Google's confirmed ranking updates, from the Search Status Dashboard (start date, days to roll out). Used when the
# live feed can't be read; the live feed is preferred because it has the newest updates.
KNOWN_UPDATES = [
    ("December 2026 core update", "2026-11-24", None), ("November 2026 core update", "2026-11-10", 14),
    ("September 2026 spam update", "2026-09-24", 14), ("August 2026 spam update", "2026-08-18", 3),
    ("June 2026 spam update", "2026-06-24", 2), ("May 2026 core update", "2026-05-21", 12),
    ("March 2026 core update", "2026-03-27", 12), ("March 2026 spam update", "2026-03-24", 1),
    ("February 2026 Discover update", "2026-02-05", 22), ("December 2025 core update", "2025-12-11", 18),
    ("August 2025 spam update", "2025-08-26", 27), ("June 2025 core update", "2025-06-30", 17),
    ("March 2025 core update", "2025-03-13", 14), ("December 2024 spam update", "2024-12-19", 7),
    ("December 2024 core update", "2024-12-12", 6), ("November 2024 core update", "2024-11-11", 24),
    ("August 2024 core update", "2024-08-15", 19), ("June 2024 spam update", "2024-06-20", 7),
    ("March 2024 spam update", "2024-03-05", 15), ("March 2024 core update", "2024-03-05", 45),
]


def _day(value: Any) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None


def _pct(now: float, before: float) -> float | None:
    return round((now - before) / before * 100, 1) if before else None


def _kind(name: str) -> str:
    n = name.lower()
    return next((k for k in ("core", "spam", "discover", "helpful content", "reviews") if k in n), "other")


# ------------------------------------------------------------------ Google updates


class Updates:
    def __init__(self, seo: Seo, http: Callable[..., Any] | None = None, today: Callable[[], date] = date.today):
        self.seo, self.http, self.today = seo, http or httpx.request, today

    def list(self) -> tuple[list[dict[str, Any]], str]:
        """Confirmed ranking updates, newest first: [{name, kind, start, end (None while rolling out)}]."""
        try:
            r = self.http("GET", STATUS_FEED, timeout=15, headers={"Accept": "application/json"})
            r.raise_for_status()
            rows = r.json()
            out = []
            for x in rows if isinstance(rows, list) else []:
                name = str(x.get("external_desc") or x.get("title") or "").strip()
                products = " ".join(str(p.get("title", "")) for p in x.get("affected_products") or [])
                if not name or not UPDATE_WORDS.search(name) or "issue" in name.lower():
                    continue
                if products and "ranking" not in products.lower() and "discover" not in name.lower():
                    continue
                start = _day(x.get("begin") or x.get("created"))
                if start:
                    out.append({"name": name, "kind": _kind(name), "start": start, "end": _day(x.get("end"))})
            if out:
                return sorted(out, key=lambda u: u["start"], reverse=True), "Google Search Status Dashboard (live)"
        except Exception:  # noqa: BLE001 - fall back to the built-in list
            pass
        out = []
        for name, start, days in KNOWN_UPDATES:
            s = date.fromisoformat(start)
            out.append({"name": name, "kind": _kind(name), "start": s,
                        "end": s + timedelta(days=days) if days else None})
        return out, "built-in list from the Google Search Status Dashboard (to December 2026)"

    def daily(self, grt: str, site: str, page: str | None = None) -> dict[date, dict[str, float]]:
        end = self.today() - timedelta(days=LAG_DAYS)
        filters = [{"dimension": "page", "operator": "equals", "expression": page}] if page else []
        rows = self.seo._rows(grt, site, end - timedelta(days=HISTORY_DAYS - 1), end, ["date"], filters)
        return {date.fromisoformat(r["date"]): r for r in rows}

    @staticmethod
    def window(days: dict[date, dict[str, float]], start: date, end: date) -> dict[str, Any] | None:
        rows = [r for d, r in days.items() if start <= d <= end]
        if len(rows) < 7:
            return None
        n = len(rows)
        clicks, imps = sum(r["clicks"] for r in rows), sum(r["impressions"] for r in rows)
        pos = sum(r["position"] * r["impressions"] for r in rows) / imps if imps else None
        return {"days": n, "clicks_per_day": round(clicks / n, 1), "impressions_per_day": round(imps / n, 1),
                "position": round(pos, 1) if pos else None}

    def effect(self, days: dict[date, dict[str, float]], u: dict[str, Any], last: date) -> dict[str, Any] | None:
        start, end = u["start"], u["end"]
        before = self.window(days, start - timedelta(days=WINDOW), start - timedelta(days=1))
        rolling = end is None or end >= last
        after_start = (end or start) + timedelta(days=1) if not rolling else start
        after = self.window(days, after_start, min(after_start + timedelta(days=WINDOW - 1), last))
        if not before or not after:
            return None
        change = _pct(after["clicks_per_day"], before["clicks_per_day"])
        out: dict[str, Any] = {"before": before, "after": after, "clicks_change_pct": change,
                               "impressions_change_pct": _pct(after["impressions_per_day"], before["impressions_per_day"])}
        if before["position"] and after["position"]:
            out["position_change"] = round(after["position"] - before["position"], 1)
        # the same weeks a year earlier show what the season alone does
        yb = self.window(days, start - timedelta(days=364 + WINDOW), start - timedelta(days=365))
        ya = self.window(days, after_start - timedelta(days=364), after_start - timedelta(days=364 - WINDOW + 1))
        season = _pct(ya["clicks_per_day"], yb["clicks_per_day"]) if yb and ya else None
        adjusted = round(change - season, 1) if change is not None and season is not None else change
        out["same_weeks_last_year_change_pct"] = season
        out["clicks_change_after_season_pct"] = adjusted if season is not None else None
        small = before["clicks_per_day"] < 3
        if adjusted is None or small:
            verdict = "too little traffic to tell"
        elif adjusted <= -20:
            verdict = "likely hit"
        elif adjusted <= -10:
            verdict = "possibly hit"
        elif adjusted >= 20:
            verdict = "likely gained"
        elif adjusted >= 10:
            verdict = "possibly gained"
        else:
            verdict = "no clear effect"
        if rolling:
            verdict += " (still rolling out: early read)"
        if season is None and not small:
            verdict += " (not adjusted for season)"
        out["verdict"] = verdict
        out["_score"] = abs(adjusted or 0) if not small else 0
        return out

    def pages(self, grt: str, site: str, u: dict[str, Any], last: date) -> dict[str, Any]:
        start, end = u["start"], u["end"] or last
        b0, b1 = start - timedelta(days=WINDOW), start - timedelta(days=1)
        a0 = min(end + timedelta(days=1), last)
        a1 = min(a0 + timedelta(days=WINDOW - 1), last)
        if a0 >= a1:
            a0, a1 = start, last
        before = {r["page"]: r for r in self.seo._rows(grt, site, b0, b1, ["page"])}
        after = {r["page"]: r for r in self.seo._rows(grt, site, a0, a1, ["page"])}
        nb, na = (b1 - b0).days + 1, (a1 - a0).days + 1
        rows = []
        for p in set(before) | set(after):
            cb, ca = before.get(p, {}).get("clicks", 0) / nb, after.get(p, {}).get("clicks", 0) / na
            if max(cb, ca) * WINDOW < 10:
                continue
            rows.append({"page": p, "clicks_per_day_before": round(cb, 1), "clicks_per_day_after": round(ca, 1),
                         "change_pct": _pct(ca, cb), "_d": ca - cb,
                         "position_before": before.get(p, {}).get("position"),
                         "position_after": after.get(p, {}).get("position")})
        rows.sort(key=lambda r: r["_d"])
        lost = [r for r in rows if r["_d"] < 0][:6]
        won = [r for r in reversed(rows) if r["_d"] > 0][:6]
        for r in lost + won:
            r.pop("_d", None)
        return {"pages_that_lost": lost, "pages_that_gained": won}

    def report(self, grt: str, ref: str, kinds: list[str] | None, page: str | None, detail: int) -> dict[str, Any]:
        site = self.seo.sc.site(grt, ref)
        updates, source = self.list()
        days = self.daily(grt, site, page)
        if not days:
            raise AdsError("Search Console has no clicks or impressions for this site in the last 16 months.")
        first, last = min(days), max(days)
        rows = []
        for u in updates:
            if kinds and u["kind"] not in kinds:
                continue
            if not first + timedelta(days=7) <= u["start"] <= last:
                continue
            e = self.effect(days, u, last)
            row = {"update": u["name"], "type": u["kind"], "started": u["start"].isoformat(),
                   "finished": u["end"].isoformat() if u["end"] else "still rolling out"}
            if e:
                row.update(e)
            else:
                row["verdict"] = "not enough data around this update"
                row["_score"] = 0
            rows.append(row)
        flagged = sorted([r for r in rows if r["_score"] >= 10], key=lambda r: -r["_score"])[:detail]
        if not page:
            by_name = {u["name"]: u for u in updates}
            for r in flagged:
                r.update(self.pages(grt, site, by_name[r["update"]], last))
        for r in rows:
            r.pop("_score", None)
        hits = [r["update"] for r in rows if r["verdict"].startswith(("likely hit", "possibly hit"))]
        gains = [r["update"] for r in rows if r["verdict"].startswith(("likely gained", "possibly gained"))]
        return {
            "site": site, "page": page, "data": f"{first} to {last}", "updates_source": source,
            "updates": rows,
            "summary": {"hit_by": hits, "gained_from": gains,
                        "pattern": _pattern(rows)},
            "how_to_read": (f"Clicks per day in the {WINDOW} days before an update starts vs the {WINDOW} days after it "
                            "finishes. 'After season' takes away what the same weeks did a year earlier. A change can "
                            "also come from the site itself (edits, outages, new pages) or competitors, so check "
                            "what else changed then. Core updates reward helpful, first-hand content site-wide; "
                            "spam updates target link schemes, scaled thin pages and site reputation abuse."),
        }


def _pattern(rows: list[dict[str, Any]]) -> str:
    core = [r for r in rows if r["type"] == "core" and r.get("clicks_change_pct") is not None]
    hit = [r for r in core if r["verdict"].startswith(("likely hit", "possibly hit"))]
    if len(hit) >= 2:
        return ("Several core updates went against the site: Google re-assesses whole-site quality in each, so "
                "improve the pages that lost (first-hand detail, clear authorship, remove or merge thin pages) "
                "rather than chasing single keywords. Recovery usually shows at a later core update.")
    if hit:
        return (f"The {hit[0]['update']} went against the site; look at the pages that lost and compare them with "
                "the pages now ranking above them.")
    if any(r["verdict"].startswith("likely gained") for r in core):
        return "Core updates have favoured the site; keep doing more of what the gaining pages do."
    return "No clear pattern: recent Google updates haven't moved this site much."


# ------------------------------------------------------------------ forecast


def _months(days: dict[date, dict[str, float]]) -> list[tuple[str, int, int, int]]:
    """Full calendar months: [(YYYY-MM, days with data, clicks, impressions)]."""
    agg: dict[str, list[int]] = {}
    for d, r in days.items():
        a = agg.setdefault(d.strftime("%Y-%m"), [0, 0, 0])
        a[0] += 1
        a[1] += r["clicks"]
        a[2] += r["impressions"]
    out = []
    for m in sorted(agg):
        y, mo = int(m[:4]), int(m[5:])
        size = ((date(y + (mo == 12), mo % 12 + 1, 1)) - date(y, mo, 1)).days
        if agg[m][0] >= size - 1:  # a full month (one missing day is fine)
            out.append((m, agg[m][0], agg[m][1], agg[m][2]))
    return out


def _fit(values: list[float]) -> tuple[float, float, float]:
    """Log-linear trend: (level now, growth per month, spread of the monthly noise in log terms)."""
    ys = [math.log(max(v, 1)) for v in values]
    n = len(ys)
    xs = list(range(n))
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs) or 1
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    resid = [y - (my + slope * (x - mx)) for x, y in zip(xs, ys)]
    spread = math.sqrt(sum(r * r for r in resid) / max(n - 2, 1))
    return math.exp(my + slope * (n - 1 - mx)), slope, spread


class Forecast:
    def __init__(self, seo: Seo, updates: Updates):
        self.seo, self.updates = seo, updates

    def run(self, grt: str, ref: str, months: int, include_quick_wins: bool) -> dict[str, Any]:
        site = self.seo.sc.site(grt, ref)
        hist = _months(self.updates.daily(grt, site))
        if len(hist) < 4:
            raise AdsError(f"Only {len(hist)} full months of Search Console data; a forecast needs at least 4.")
        labels = [m for m, *_ in hist]
        clicks = [c for _, n, c, _ in hist]
        imps = [i for _, n, _, i in hist]
        # season: each calendar month vs its year's average, only when that month exists a year earlier, damped by
        # half because one year of history is a noisy guide
        season = {m[5:]: 1.0 for m in labels}
        if len(hist) >= 13:
            last12 = hist[-12:]
            year_before = {m[5:]: c for m, _, c, _ in hist[:-12]}
            avg = sum(c for _, _, c, _ in last12) / 12
            for m, _, c, _ in last12:
                prior = year_before.get(m[5:])
                raw = ((c + prior) / 2 if prior else c) / avg if avg else 1
                season[m[5:]] = 1 + 0.5 * (raw - 1)
        recent = hist[-12:]
        level, g, spread = _fit([c / season.get(m[5:], 1) for m, _, c, _ in recent])
        ilevel, ig, _ = _fit([i / season.get(m[5:], 1) for m, _, _, i in recent])
        g, ig = max(min(g, 0.06), -0.06), max(min(ig, 0.06), -0.06)  # at most ±6% a month, compounding
        spread = max(spread, 0.08)

        wins = 0.0
        if include_quick_wins:
            sd = self.seo.striking_distance(grt, site, 90, 20, 4, 20, None, 1000)
            wins = sum(next((v for k, v in r.items() if k.startswith("estimated_extra_clicks")), 0)
                       for r in sd["rows"]) / 3  # per month
        y, mo = int(labels[-1][:4]), int(labels[-1][5:])
        rows = []
        for h in range(1, months + 1):
            mo += 1
            if mo > 12:
                y, mo = y + 1, 1
            key = f"{mo:02d}"
            s = season.get(key, 1)
            base = level * math.exp(g * h) * s
            band = math.exp(1.0 * spread * math.sqrt(h))
            row = {"month": f"{y}-{key}", "clicks": round(base), "clicks_low": round(base / band),
                   "clicks_high": round(base * band), "impressions": round(ilevel * math.exp(ig * h) * s)}
            if include_quick_wins:
                ramp = min(1.0, h / 4)  # fixes take a few months to show
                row["clicks_with_quick_wins"] = round(base + wins * 0.35 * ramp)
            rows.append(row)
        cv = spread
        confidence = "low" if len(hist) < 9 or cv > 0.35 else "medium"
        total_next = sum(r["clicks"] for r in rows[:12])
        total_last = sum(clicks[-min(months, len(clicks)):])
        ups, _ = self.updates.list()
        core_per_year = sum(1 for u in ups if u["kind"] == "core"
                            and u["start"] >= self.updates.today() - timedelta(days=365))
        out: dict[str, Any] = {
            "site": site,
            "history": [{"month": m, "clicks": c, "impressions": i} for m, _, c, i in hist],
            "forecast": rows,
            "trend": {"clicks_per_month_change_pct": round((math.exp(g) - 1) * 100, 1),
                      "impressions_per_month_change_pct": round((math.exp(ig) - 1) * 100, 1),
                      "seasonality": "from one year of history" if len(hist) >= 13 else "not enough history (needs 13 months)"},
            "next_vs_last": {"months": len(rows[:12]), "clicks_forecast": total_next, "clicks_last_period": total_last},
            "confidence": confidence,
            "risks": [f"Google ran {core_per_year} core updates in the last year; each can move a site's traffic "
                      "20% or more either way, and none can be predicted. algo_updates shows how this site reacted "
                      "before.",
                      "AI Overviews and AI Mode can lower clicks even when positions hold; watch impressions vs "
                      "clicks."],
            "label": ("ESTIMATE, not a prediction. A projection of this site's own Search Console trend and season, "
                      "with a range that widens each month. Review it monthly against what actually happened."),
        }
        if include_quick_wins:
            out["quick_wins"] = {
                "extra_clicks_per_month_if_all_reached_target": round(wins),
                "assumed": "35% of that, phased in over 4 months, because not every page will reach its target",
                "from": "gsc_striking_distance (searches at positions 4-20); keyword_gaps and seo_action_plan say how"}
        return out


# ------------------------------------------------------------------ AI answers


class Engines:
    """Ask one AI engine one question with web search on; return the answer text and the web pages it cited."""

    def __init__(self, settings: Settings, search: Search, http: Callable[..., Any] | None = None):
        self.s, self.search, self.http = settings, search, http or httpx.request

    def available(self) -> list[str]:
        out = []
        if self.s.gemini_api_key:
            out.append("gemini")
        if self.s.openai_api_key:
            out.append("chatgpt")
        if self.s.perplexity_api_key:
            out.append("perplexity")
        if self.search.key:
            out.append("web_search")
        return out

    def ask(self, engine: str, prompt: str, country: str | None) -> dict[str, Any]:
        if engine == "web_search":
            res = self.search(prompt, country, 20)
            return {"text": "", "sources": [{"url": r["url"], "title": r["title"]} for r in res]}
        r = getattr(self, "_" + engine)(prompt)
        if r.status_code in (401, 403):
            raise AdsError(f"The {engine} API key was refused (DEPLOY.md, Phase 10).")
        if r.status_code == 429:
            raise AdsError(f"The {engine} API's free limit or rate limit is reached; try later.")
        if r.status_code >= 400:
            raise AdsError(f"{engine} API error {r.status_code}.")
        return getattr(self, "_read_" + engine)(r.json())

    def _gemini(self, prompt):
        return self.http("POST", f"https://generativelanguage.googleapis.com/v1beta/models/{self.s.gemini_model}"
                                 ":generateContent", headers={"x-goog-api-key": self.s.gemini_api_key},
                         json={"contents": [{"parts": [{"text": prompt}]}], "tools": [{"google_search": {}}]},
                         timeout=60)

    @staticmethod
    def _read_gemini(d):
        c = (d.get("candidates") or [{}])[0]
        text = " ".join(p.get("text", "") for p in (c.get("content") or {}).get("parts") or [])
        src = []
        for ch in (c.get("groundingMetadata") or {}).get("groundingChunks") or []:
            web = ch.get("web") or {}
            # Gemini gives a redirect link; its title is the site's domain
            src.append({"url": web.get("uri", ""), "title": web.get("title", ""), "domain": web.get("title", "")})
        return {"text": text, "sources": src}

    def _chatgpt(self, prompt):
        return self.http("POST", "https://api.openai.com/v1/responses",
                         headers={"Authorization": f"Bearer {self.s.openai_api_key}"},
                         json={"model": self.s.openai_model, "tools": [{"type": "web_search"}], "input": prompt},
                         timeout=90)

    @staticmethod
    def _read_chatgpt(d):
        text, src = [], []
        for item in d.get("output") or []:
            for c in item.get("content") or [] if item.get("type") == "message" else []:
                text.append(c.get("text", ""))
                for a in c.get("annotations") or []:
                    if a.get("type") == "url_citation" and a.get("url"):
                        src.append({"url": a["url"], "title": a.get("title", "")})
        return {"text": " ".join(text), "sources": src}

    def _perplexity(self, prompt):
        return self.http("POST", "https://api.perplexity.ai/chat/completions",
                         headers={"Authorization": f"Bearer {self.s.perplexity_api_key}"},
                         json={"model": self.s.perplexity_model, "messages": [{"role": "user", "content": prompt}]},
                         timeout=60)

    @staticmethod
    def _read_perplexity(d):
        text = ((d.get("choices") or [{}])[0].get("message") or {}).get("content", "")
        src = [{"url": x.get("url", ""), "title": x.get("title", "")} for x in d.get("search_results") or []]
        if not src:
            src = [{"url": u, "title": ""} for u in d.get("citations") or []]
        return {"text": text, "sources": src}


def _src_domain(s: dict[str, Any]) -> str:
    # Gemini's links are redirects, so its sources carry the site's domain separately
    return domain(s["domain"]) if s.get("domain") else domain(s.get("url", "")) if s.get("url") else ""


def _mentioned(text: str, names: list[str]) -> bool:
    t = " " + re.sub(r"\s+", " ", text.lower()) + " "
    return any(re.search(r"(?<![a-z0-9])" + re.escape(n.lower()) + r"(?![a-z0-9])", t) for n in names if n)


class AiVisibility:
    def __init__(self, seo: Seo, engines: Engines):
        self.seo, self.engines = seo, engines

    def prompts_from_gsc(self, grt: str, site: str, brand: list[str], n: int) -> list[str]:
        start = date.today() - timedelta(days=LAG_DAYS + 89)
        rows = self.seo._rows(grt, site, start, start + timedelta(days=89), ["query"])
        out = []
        for r in sorted(rows, key=lambda r: -r["impressions"]):
            q = r["query"]
            if len(q.split()) < 2 or r["position"] > 30 or _mentioned(q, brand):
                continue
            out.append(q)
            if len(out) >= n:
                break
        return out

    def check(self, grt: str | None, site: str, prompts: list[str], engines: list[str] | None, brand_names: list[str],
              competitors: list[str], where: str, country: str | None) -> dict[str, Any]:
        host = domain(site.replace("sc-domain:", ""))
        brand = [b for b in brand_names if b] or [host.split(".")[0]]
        have = self.engines.available()
        use = [e for e in (engines or have) if e in have]
        missing = [e for e in (engines or []) if e not in have]
        if not use:
            raise AdsError("No AI engine is set up yet. Add a free Gemini API key (DEPLOY.md, Phase 10) for Google's "
                           "AI answers; ChatGPT and Perplexity keys are optional.")
        if not prompts:
            if not grt:
                raise AdsError("Give the prompts to check.")
            prompts = self.prompts_from_gsc(grt, self.seo.sc.site(grt, site), brand, 6)
            if not prompts:
                raise AdsError("No non-brand searches in Search Console to check; give the prompts.")
        prompts = [p.strip() for p in prompts if p.strip()][:MAX_PROMPTS]
        asked = [(p if not where or where.lower() in p.lower() else f"{p} in {where}") for p in prompts]
        comp = {domain(c) for c in competitors if c}

        def one(job):
            e, i = job
            try:
                return e, i, self.engines.ask(e, asked[i], country), None
            except AdsError as err:
                return e, i, None, str(err)

        jobs = [(e, i) for e in use for i in range(len(prompts))]
        with ThreadPoolExecutor(max_workers=6) as pool:
            answers = list(pool.map(one, jobs))
        results: dict[str, list[dict[str, Any]]] = {e: [] for e in use}
        errors, others = [], {}
        for e, i, ans, err in answers:
            if err:
                errors.append(f"{e}: {err}")
                results[e].append({"prompt": asked[i], "error": err})
                continue
            doms = [_src_domain(s) for s in ans["sources"]]
            rank = next((n + 1 for n, d in enumerate(doms) if d == host or d.endswith("." + host)), None)
            row = {"prompt": asked[i], "cited": rank is not None, "cited_rank": rank,
                   "cited_page": ans["sources"][rank - 1]["url"] if rank and e != "gemini" else None,
                   "named_in_answer": _mentioned(ans["text"], brand) if e != "web_search" else None,
                   "sources": len(doms),
                   "competitors_cited": sorted({d for d in doms if d in comp})}
            if e == "web_search":
                row = {"prompt": asked[i], "in_top_20": rank is not None, "position": rank,
                       "page": ans["sources"][rank - 1]["url"] if rank else None,
                       "competitors_in_top_20": sorted({d for d in doms if d in comp})}
            for d in set(doms):
                if d and d != host:
                    others.setdefault(d, set()).add(i)
            results[e].append(row)
        summary = {}
        for e, rows in results.items():
            ok = [r for r in rows if "error" not in r]
            if e == "web_search":
                summary[e] = {"in_top_20": f"{sum(r['in_top_20'] for r in ok)} of {len(ok)}"}
            else:
                summary[e] = {"cited": f"{sum(r['cited'] for r in ok)} of {len(ok)}",
                              "named": f"{sum(bool(r['named_in_answer']) for r in ok)} of {len(ok)}"}
        top = sorted(others.items(), key=lambda kv: -len(kv[1]))[:12]
        out = {
            "site": host, "brand_names": brand, "engines": use, "prompts": asked, "summary": summary,
            "results": results,
            "most_cited_other_sites": [{"site": d, "prompts": len(p)} for d, p in top],
            "next_steps": ("For prompts where others are cited and this site isn't: open the cited pages and the "
                           "site's matching page side by side, then add what they have (a direct answer in the first "
                           "lines, prices, specs, comparisons, FAQs, author and date), allow AI crawlers "
                           "(ai_readiness_audit), and earn mentions on the sites cited most. Re-check monthly."),
            "label": ("A SAMPLE, not a ranking: AI answers change from one ask to the next and by user and place. "
                      "Compare the share cited over several checks rather than single answers."),
        }
        if "web_search" in use:
            out["web_search_note"] = ("web_search is the Brave web index's top 20 (used by Claude and other AI tools "
                                      "to find pages), not an AI answer.")
        if missing:
            out["not_set_up"] = [f"{e}: no API key (DEPLOY.md, Phase 10)" for e in missing]
        if errors:
            out["errors"] = errors[:10]
        return out


# ------------------------------------------------------------------ tools


def register_ai_tools(mcp: FastMCP, w: Writer, settings: Settings, seo: Seo) -> tuple[AiVisibility, Updates, Forecast]:
    search = Search(getattr(settings, "brave_api_key", None))
    vis = AiVisibility(seo, Engines(settings, search))
    upd = Updates(seo)
    fc = Forecast(seo, upd)

    @mcp.tool(annotations=READ_ONLY)
    async def ai_visibility_check(
        site: Annotated[str, Field(description="The website, e.g. zwore.pk.")],
        prompts: Annotated[list[str] | None, Field(description=(
            f"Up to {MAX_PROMPTS} questions or searches people ask, e.g. 'best leather wallet brands in Pakistan'. "
            "Empty = the site's top non-brand searches from Search Console."))] = None,
        engines: Annotated[list[Literal["gemini", "chatgpt", "perplexity", "web_search"]] | None, Field(description=(
            "Default: every engine with a key. gemini = Google's Gemini answering with Google Search."))] = None,
        brand_names: Annotated[list[str] | None, Field(description="How the brand is written, e.g. ['Zwore']. Default: from the domain.")] = None,
        competitors: Annotated[list[str] | None, Field(description="Competitor sites to watch, e.g. ['bagsbazar.pk'].")] = None,
        where: Annotated[str, Field(description="Place added to each prompt that doesn't name one, e.g. 'Pakistan'.")] = "",
        country: Annotated[str | None, Field(description="Two-letter country for web_search, e.g. PK.")] = None,
    ) -> dict[str, Any]:
        """AI answer visibility: asks AI engines that search the web (Gemini with Google Search, ChatGPT, Perplexity,
        each when its key is set up) the prompts, and reports per engine whether the site is cited as a source, named
        in the answer, which competitors are cited, and the sites cited most. A sample, not a ranking; re-check
        monthly. Each prompt is one call per engine."""
        return await w.run("ai_visibility_check", None, lambda user, grt: vis.check(
            grt, site, prompts or [], engines, brand_names or [], competitors or [], where, country))

    @mcp.tool(annotations=READ_ONLY)
    async def algo_updates(
        site: Annotated[str, Field(description="The website, e.g. zwore.pk or sc-domain:zwore.pk.")],
        types: Annotated[list[Literal["core", "spam", "discover", "helpful content", "reviews", "other"]] | None,
                         Field(description="Only these kinds of update. Default: all.")] = None,
        page: Annotated[str | None, Field(description="One page, exactly as in Search Console. Default: the whole site.")] = None,
        detail_updates: Annotated[int, Field(ge=0, le=5, description="For the updates that moved the site most, list the pages that lost and gained.")] = 3,
    ) -> dict[str, Any]:
        """Google's confirmed ranking updates (core, spam, Discover; from the Google Search Status Dashboard) over the
        site's Search Console traffic for the last 16 months: clicks, impressions and position in the 4 weeks
        before vs after each, adjusted for season where a year earlier exists, a verdict (likely hit, gained, no
        clear effect), and for the biggest moves the pages that lost and gained. Show it as a traffic chart with the
        updates marked."""
        return await w.run("algo_updates", None, lambda user, grt: upd.report(grt, site, types, page, detail_updates))

    @mcp.tool(annotations=READ_ONLY)
    async def seo_forecast(
        site: Annotated[str, Field(description="The website, e.g. zwore.pk or sc-domain:zwore.pk.")],
        months: Annotated[int, Field(ge=3, le=12)] = 12,
        include_quick_wins: Annotated[bool, Field(description="Add a second line: the trend plus a share of the extra clicks the open striking-distance searches could bring.")] = True,
    ) -> dict[str, Any]:
        """A 3-12 month organic clicks and impressions ESTIMATE from the site's own Search Console history: trend
        and season, a low-high range that widens each month, an optional line with quick wins done, a confidence
        level and the risks (Google updates, AI answers). A projection, not a prediction: label it so, and show it
        as a chart of history plus the forecast band."""
        return await w.run("seo_forecast", None, lambda user, grt: fc.run(grt, site, months, include_quick_wins))

    return vis, upd, fc
