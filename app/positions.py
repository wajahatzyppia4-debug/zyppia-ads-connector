"""Analyst step 1: where ads show (impression share, top of page, absolute top) and why they miss auctions.

position_analysis reads Google Ads' own share metrics for Search campaigns and keywords, splits missed
impressions into "budget ran out" and "ad rank too low" (bid or quality), and turns each pattern into a
plain verdict with the change tool that would fix it (calling that tool only previews).

auction_insights reads Google Ads' Auction insights report from a file the person downloads: Google
doesn't give competitor auction data to API developers, so this is the only way to get it.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, timedelta
from typing import Any

from .ads import Account, AdsError, AdsGateway, pretty_id

MANUAL = {"MANUAL_CPC", "ENHANCED_CPC", "MANUAL_CPM", "MANUAL_CPV"}
PRIORITY = {"high": 0, "medium": 1, "low": 2}

CAMPAIGN_CORE = [
    "campaign.id", "campaign.name", "campaign.bidding_strategy_type", "campaign_budget.amount_micros",
    "metrics.impressions", "metrics.clicks", "metrics.cost_micros", "metrics.conversions", "metrics.conversions_value",
    "metrics.average_cpc", "metrics.search_impression_share", "metrics.search_top_impression_share",
    "metrics.search_absolute_top_impression_share", "metrics.search_budget_lost_impression_share",
    "metrics.search_rank_lost_impression_share", "metrics.top_impression_percentage",
    "metrics.absolute_top_impression_percentage",
]
CAMPAIGN_EXTRA = [
    "metrics.search_budget_lost_top_impression_share", "metrics.search_rank_lost_top_impression_share",
    "metrics.search_budget_lost_absolute_top_impression_share", "metrics.search_rank_lost_absolute_top_impression_share",
    "campaign.target_cpa.target_cpa_micros", "campaign.maximize_conversions.target_cpa_micros",
    "campaign.target_roas.target_roas", "campaign.maximize_conversion_value.target_roas",
]
KEYWORD_CORE = [
    "campaign.id", "campaign.name", "ad_group.id", "ad_group.name", "ad_group_criterion.criterion_id",
    "ad_group_criterion.keyword.text", "ad_group_criterion.keyword.match_type",
    "ad_group_criterion.effective_cpc_bid_micros", "ad_group_criterion.quality_info.quality_score",
    "ad_group_criterion.quality_info.creative_quality_score", "ad_group_criterion.quality_info.post_click_quality_score",
    "ad_group_criterion.quality_info.search_predicted_ctr",
    "metrics.impressions", "metrics.clicks", "metrics.cost_micros", "metrics.conversions", "metrics.conversions_value",
    "metrics.average_cpc", "metrics.search_impression_share", "metrics.search_top_impression_share",
    "metrics.search_absolute_top_impression_share", "metrics.search_rank_lost_impression_share",
    "metrics.top_impression_percentage", "metrics.absolute_top_impression_percentage",
]
KEYWORD_EXTRA = ["metrics.search_rank_lost_top_impression_share", "metrics.search_rank_lost_absolute_top_impression_share"]

GLOSSARY = {
    "impression_share": "Of all the times your ads could have shown, how often they did.",
    "top_of_page_rate": "Of the times your ads showed, how often they were above the normal results.",
    "absolute_top_rate": "Of the times your ads showed, how often they were the very first ad.",
    "top_impression_share": "Of all the times you could have been above the results, how often you were.",
    "lost_to_budget": "Missed because the daily budget ran out.",
    "lost_to_rank": "Missed because the ad rank was too low: the bid, the ad's quality, or both.",
}


def _m(v: Any) -> float:
    return round((v or 0) / 1_000_000, 2)


def pct(v: Any) -> float | None:
    """Google gives shares as 0-1 fractions; show them as percentages."""
    return None if v is None else round(float(v) * 100, 1)


def period(days: int) -> tuple[str, str]:
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    return start.isoformat(), end.isoformat()


def _cpa(cost: float, conv: float) -> float | None:
    return round(cost / conv, 2) if conv else None


def _finding(priority: str, kind: str, text: str, action: str, tool: str | None = None,
             arguments: dict[str, Any] | None = None, impact: float = 0.0) -> dict[str, Any]:
    f: dict[str, Any] = {"priority": priority, "type": kind, "finding": text, "action": action, "_impact": impact}
    if tool:
        f["fix_with"] = {"tool": tool, "arguments": arguments or {}}
    return f


# --------------------------------------------------------------------- verdicts (pure, tested)


def campaign_verdicts(r: dict[str, Any], target_cpa: float | None, currency: str, avg_qs: float | None,
                      customer_id: str) -> list[dict[str, Any]]:
    name, cid = r.get("campaign.name"), str(r.get("campaign.id"))
    cost, conv = _m(r.get("metrics.cost_micros")), r.get("metrics.conversions") or 0
    cpa = _cpa(cost, conv)
    imp_share = r.get("metrics.search_impression_share")
    top_share = r.get("metrics.search_top_impression_share")
    lost_budget = r.get("metrics.search_budget_lost_impression_share") or 0
    lost_rank = r.get("metrics.search_rank_lost_impression_share") or 0
    abs_rate = r.get("metrics.absolute_top_impression_percentage") or 0
    strategy = r.get("campaign.bidding_strategy_type") or ""
    budget = _m(r.get("campaign_budget.amount_micros"))
    good = bool(conv) and (target_cpa is None or (cpa or 0) <= target_cpa * 1.2)
    poor = (target_cpa is not None and ((not conv and cost >= target_cpa * 2) or (cpa and cpa > target_cpa * 1.5)))
    base = {"customer_id": customer_id, "campaign_id": cid}
    out: list[dict[str, Any]] = []

    if lost_budget >= 0.15:
        if good:
            new = round(budget * (1 + min(max(lost_budget, 0.15), 0.3)), 2)
            out.append(_finding(
                "high" if lost_budget >= 0.3 else "medium", "budget",
                f"'{name}' converts well (cost per conversion {cpa:,.2f} {currency}) but missed {pct(lost_budget)}% of "
                f"searches because its {budget:,.2f}/day budget ran out.",
                f"Raise the daily budget to about {new:,.2f} {currency}. This is the cheapest growth in the account.",
                "update_budget", {**base, "daily_amount": new}, impact=lost_budget * cost))
        elif poor:
            out.append(_finding(
                "medium", "budget",
                f"'{name}' runs out of budget ({pct(lost_budget)}% of searches missed), but each conversion costs "
                + (f"{cpa:,.2f}" if cpa else "money with none so far") + f" against a target of {target_cpa:,.2f} {currency}.",
                "Don't add budget yet. First cut waste: block bad search terms (add_negative_keywords), pause keywords "
                "that never convert, and lower bids. That frees budget for the searches that work."))
        else:
            out.append(_finding(
                "medium", "budget",
                f"'{name}' missed {pct(lost_budget)}% of searches because its {budget:,.2f}/day budget ran out.",
                "Raise the budget if these leads are worth it, or narrow keywords and locations so the budget lasts all day.",
                "update_budget", {**base, "daily_amount": round(budget * 1.2, 2)}, impact=lost_budget * cost * 0.5))

    if lost_rank >= 0.25:
        quality_problem = avg_qs is not None and avg_qs < 6
        if quality_problem:
            out.append(_finding(
                "high" if lost_rank >= 0.5 else "medium", "ad rank",
                f"'{name}' missed {pct(lost_rank)}% of searches because of low ad rank, and its keywords' average Quality "
                f"Score is only {avg_qs:.1f}/10.",
                "The fix is quality, not a higher bid: put the keyword in the headlines, split big ad groups into tighter "
                "themes, and make the landing page match the search. A higher bid would cost more per click."))
        elif strategy in MANUAL:
            out.append(_finding(
                "high" if lost_rank >= 0.5 and good else "medium", "ad rank",
                f"'{name}' missed {pct(lost_rank)}% of searches because its bids are too low to win the auction"
                + (f" (Quality Score is fine at {avg_qs:.1f}/10)." if avg_qs is not None else "."),
                "Raise bids on the keywords that already convert (see the keyword list: raise_bid items)."
                if good else "Raise bids only on keywords that convert; leave the rest."))
        else:
            target = r.get("campaign.target_cpa.target_cpa_micros") or r.get("campaign.maximize_conversions.target_cpa_micros")
            roas = r.get("campaign.target_roas.target_roas") or r.get("campaign.maximize_conversion_value.target_roas")
            if target and good:
                new = round(_m(target) * 1.15, 2)
                out.append(_finding(
                    "medium", "ad rank",
                    f"'{name}' uses {strategy.replace('_', ' ').lower()} with a target of {_m(target):,.2f} {currency} per "
                    f"conversion and misses {pct(lost_rank)}% of searches on ad rank. The target may be too strict.",
                    f"Loosen the target to about {new:,.2f} {currency} so Google can bid into more auctions.",
                    "set_bidding_strategy", {**base, "strategy": "maximize_conversions", "target_cpa": new},
                    impact=lost_rank * cost * 0.5))
            elif roas and good:
                new = round(float(roas) * 0.9, 2)
                out.append(_finding(
                    "medium", "ad rank",
                    f"'{name}' has a target ROAS of {float(roas):.0%} and misses {pct(lost_rank)}% of searches on ad rank.",
                    f"Lower the target ROAS a little (to {new:.0%}) to win more auctions.",
                    "set_bidding_strategy", {**base, "strategy": "maximize_conversion_value", "target_roas": new},
                    impact=lost_rank * cost * 0.5))
            else:
                out.append(_finding(
                    "low", "ad rank",
                    f"'{name}' misses {pct(lost_rank)}% of searches on ad rank ({strategy.replace('_', ' ').lower()} "
                    "bidding sets the bids).",
                    "Improve ad relevance and landing pages; with smart bidding, Google raises bids by itself once "
                    "conversions come in."))

    if imp_share is not None and top_share is not None and imp_share >= 0.3 and top_share < imp_share * 0.5:
        out.append(_finding(
            "medium" if good else "low", "position",
            f"'{name}' shows for {pct(imp_share)}% of searches, but is above the normal results only {pct(top_share)}% "
            "of the time, so most impressions are at the bottom of the page where few people click.",
            "To move up: raise bids on the best keywords (manual CPC), or improve ad relevance and use more extensions "
            "(sitelinks, callouts), which also lift ad rank."))

    if abs_rate >= 0.7 and target_cpa and cpa and cpa > target_cpa * 1.3:
        out.append(_finding(
            "medium", "overpaying",
            f"'{name}' is the very first ad {pct(abs_rate)}% of the time, but each conversion costs {cpa:,.2f} "
            f"{currency} against a target of {target_cpa:,.2f}.",
            "Test lower bids (10-20%). Position 2-3 is often much cheaper with nearly the same conversions."))

    if good and lost_budget < 0.1 and lost_rank < 0.1 and imp_share and imp_share >= 0.8:
        out.append(_finding(
            "low", "growth",
            f"'{name}' already shows for {pct(imp_share)}% of its searches and converts well, so there's little room left.",
            "Grow by adding new keywords (keyword_research) rather than bigger bids or budget."))
    return out


def keyword_verdicts(r: dict[str, Any], target_cpa: float | None, currency: str, strategy: str,
                     customer_id: str) -> list[dict[str, Any]]:
    text = r.get("ad_group_criterion.keyword.text")
    ident = f"{r.get('ad_group.id')}~{r.get('ad_group_criterion.criterion_id')}"
    cost, conv = _m(r.get("metrics.cost_micros")), r.get("metrics.conversions") or 0
    cpa = _cpa(cost, conv)
    lost_rank = r.get("metrics.search_rank_lost_impression_share") or 0
    top_share = r.get("metrics.search_top_impression_share")
    abs_rate = r.get("metrics.absolute_top_impression_percentage") or 0
    qs = r.get("ad_group_criterion.quality_info.quality_score")
    bid = _m(r.get("ad_group_criterion.effective_cpc_bid_micros"))
    manual = strategy in MANUAL
    good = bool(conv) and (target_cpa is None or (cpa or 0) <= target_cpa)
    out: list[dict[str, Any]] = []

    if not conv and target_cpa and cost >= target_cpa * 1.5:
        out.append(_finding(
            "high", "waste", f"Keyword '{text}' spent {cost:,.2f} {currency} with no conversions "
                             f"(1.5x your cost per conversion).",
            "Pause it, or check its search terms and block the bad ones.",
            "set_status", {"customer_id": customer_id, "entity": "keyword", "ids": [ident], "status": "PAUSED"},
            impact=cost))
    elif conv and target_cpa and cpa and cpa > target_cpa * 2 and manual and bid:
        new = round(bid * 0.8, 2)
        out.append(_finding(
            "medium", "lower_bid", f"Keyword '{text}' converts, but at {cpa:,.2f} {currency} each (over 2x target).",
            f"Lower its bid from {bid:,.2f} to {new:,.2f}.",
            "update_bids", {"customer_id": customer_id, "level": "keyword", "bids": [{"id": ident, "cpc_bid": new}]},
            impact=cost - conv * target_cpa))

    if good and (lost_rank >= 0.3 or (top_share is not None and top_share < 0.5) or abs_rate < 0.2):
        why = (f"misses {pct(lost_rank)}% of searches on ad rank" if lost_rank >= 0.3
               else f"is above the results only {pct(top_share)}% of the time" if top_share is not None and top_share < 0.5
               else f"is the first ad only {pct(abs_rate)}% of the time")
        if manual and bid:
            new = round(bid * 1.15, 2)
            out.append(_finding(
                "high" if lost_rank >= 0.4 else "medium", "raise_bid",
                f"Keyword '{text}' converts well ({conv:.0f} conversions" + (f", {cpa:,.2f} {currency} each" if cpa else "")
                + f") but {why}.",
                f"Raise its bid from {bid:,.2f} to {new:,.2f} (+15%), then check again in 1-2 weeks.",
                "update_bids", {"customer_id": customer_id, "level": "keyword", "bids": [{"id": ident, "cpc_bid": new}]},
                impact=conv * max(lost_rank, 0.1) * (target_cpa or cpa or 1)))
        else:
            out.append(_finding(
                "low", "raise_bid", f"Keyword '{text}' converts well but {why}.",
                "Smart bidding sets this bid. Loosen the campaign's target or improve this keyword's ad and landing page."))

    if qs is not None and qs <= 5 and cost > 0:
        parts = []
        for field, label, fix in (
            ("search_predicted_ctr", "expected click rate", "write headlines that repeat the search words"),
            ("creative_quality_score", "ad relevance", "put this keyword in an ad group with ads written for it"),
            ("post_click_quality_score", "landing page", "send it to a page about exactly this"),
        ):
            if r.get(f"ad_group_criterion.quality_info.{field}") == "BELOW_AVERAGE":
                parts.append((label, fix))
        out.append(_finding(
            "medium" if cost >= (target_cpa or 0) * 0.5 else "low", "quality",
            f"Keyword '{text}' has Quality Score {qs}/10" + (
                " (below average: " + ", ".join(p[0] for p in parts) + ")" if parts else "") + ", so each click costs more.",
            ("Fix: " + "; ".join(p[1] for p in parts) + ".") if parts else
            "Make the ads and landing page match this keyword more closely."))
    return out


# --------------------------------------------------------------------- analysis


class PositionAnalysis:
    def __init__(self, ads: AdsGateway, grt: str, acct: Account, days: int, campaign_id: str | None = None,
                 target_cpa: float | None = None, max_keywords: int = 50):
        self.ads, self.grt, self.acct = ads, grt, acct
        self.start, self.end = period(days)
        self.campaign_id = re.sub(r"\D", "", campaign_id or "") or None
        self.target_cpa = target_cpa
        self.max_keywords = max_keywords
        self.notes: list[str] = []

    def q(self, core: list[str], extra: list[str], resource: str, where: str, order: str, limit: int) -> list[dict]:
        """Ask for every field; if Google refuses an optional one, ask again with the core fields."""
        for fields in (core + extra, core):
            query = f"SELECT {', '.join(fields)} FROM {resource} WHERE {where} ORDER BY {order} LIMIT {limit}"
            try:
                return self.ads.search(self.grt, self.acct, query, limit)[0]
            except Exception as e:  # noqa: BLE001
                if fields == core:
                    raise
                self.notes.append(f"Some {resource} details weren't available ({str(e)[:120]}); showing the main ones.")
        return []

    def run(self) -> dict[str, Any]:
        cid = pretty_id(self.acct.customer_id)
        cur = self.acct.currency
        where = (f"segments.date BETWEEN '{self.start}' AND '{self.end}' AND campaign.status = 'ENABLED' "
                 "AND campaign.advertising_channel_type = 'SEARCH' AND metrics.impressions > 0")
        if self.campaign_id:
            where += f" AND campaign.id = {self.campaign_id}"
        camps = self.q(CAMPAIGN_CORE, CAMPAIGN_EXTRA, "campaign", where, "metrics.cost_micros DESC", 200)
        if not camps:
            return {"account": f"{self.acct.name} ({cid})", "period": f"{self.start} to {self.end}",
                    "note": "No running Search campaigns with impressions in this period. Impression share and top of "
                            "page numbers only exist for Search."}
        kw_where = where + " AND ad_group_criterion.status = 'ENABLED' AND ad_group.status = 'ENABLED'"
        kws = self.q(KEYWORD_CORE, KEYWORD_EXTRA, "keyword_view", kw_where, "metrics.cost_micros DESC", self.max_keywords)

        cost = sum(_m(r.get("metrics.cost_micros")) for r in camps)
        conv = sum(r.get("metrics.conversions") or 0 for r in camps)
        target = self.target_cpa or _cpa(cost, conv)
        target_note = ("your target" if self.target_cpa else "the account's average cost per conversion") if target else None

        qs_by_campaign: dict[str, list[tuple[int, float]]] = {}
        for k in kws:
            if k.get("ad_group_criterion.quality_info.quality_score"):
                qs_by_campaign.setdefault(str(k["campaign.id"]), []).append(
                    (k["ad_group_criterion.quality_info.quality_score"], max(k.get("metrics.impressions") or 0, 1)))
        avg_qs = {c: sum(q * w for q, w in v) / sum(w for _, w in v) for c, v in qs_by_campaign.items()}
        strategy = {str(c["campaign.id"]): c.get("campaign.bidding_strategy_type") or "" for c in camps}

        findings: list[dict[str, Any]] = []
        campaigns = []
        for c in camps:
            fs = campaign_verdicts(c, target, cur, avg_qs.get(str(c["campaign.id"])), cid)
            for f in fs:
                f["campaign"] = c["campaign.name"]
            findings += fs
            c_cost, c_conv = _m(c.get("metrics.cost_micros")), c.get("metrics.conversions") or 0
            campaigns.append({
                "campaign": c["campaign.name"], "campaign_id": str(c["campaign.id"]),
                "bidding": (c.get("campaign.bidding_strategy_type") or "").replace("_", " ").lower(),
                "daily_budget": _m(c.get("campaign_budget.amount_micros")),
                "cost": c_cost, "conversions": round(c_conv, 1), "cost_per_conversion": _cpa(c_cost, c_conv),
                "avg_cpc": c.get("metrics.average_cpc"),
                "impression_share_%": pct(c.get("metrics.search_impression_share")),
                "top_impression_share_%": pct(c.get("metrics.search_top_impression_share")),
                "absolute_top_impression_share_%": pct(c.get("metrics.search_absolute_top_impression_share")),
                "top_of_page_rate_%": pct(c.get("metrics.top_impression_percentage")),
                "absolute_top_rate_%": pct(c.get("metrics.absolute_top_impression_percentage")),
                "lost_to_budget_%": pct(c.get("metrics.search_budget_lost_impression_share")),
                "lost_to_rank_%": pct(c.get("metrics.search_rank_lost_impression_share")),
                "lost_top_to_budget_%": pct(c.get("metrics.search_budget_lost_top_impression_share")),
                "lost_top_to_rank_%": pct(c.get("metrics.search_rank_lost_top_impression_share")),
                "avg_quality_score": round(avg_qs[str(c["campaign.id"])], 1) if str(c["campaign.id"]) in avg_qs else None,
            })
        keywords = []
        for k in kws:
            fs = keyword_verdicts(k, target, cur, strategy.get(str(k["campaign.id"]), ""), cid)
            for f in fs:
                f["campaign"] = k["campaign.name"]
                f["keyword"] = k.get("ad_group_criterion.keyword.text")
            findings += fs
            k_cost, k_conv = _m(k.get("metrics.cost_micros")), k.get("metrics.conversions") or 0
            keywords.append({
                "keyword": k.get("ad_group_criterion.keyword.text"),
                "match": (k.get("ad_group_criterion.keyword.match_type") or "").lower(),
                "id": f"{k['ad_group.id']}~{k['ad_group_criterion.criterion_id']}",
                "campaign": k["campaign.name"], "ad_group": k["ad_group.name"],
                "max_cpc": _m(k.get("ad_group_criterion.effective_cpc_bid_micros")) or None,
                "avg_cpc": k.get("metrics.average_cpc"), "cost": k_cost, "conversions": round(k_conv, 1),
                "cost_per_conversion": _cpa(k_cost, k_conv),
                "quality_score": k.get("ad_group_criterion.quality_info.quality_score"),
                "impression_share_%": pct(k.get("metrics.search_impression_share")),
                "top_impression_share_%": pct(k.get("metrics.search_top_impression_share")),
                "absolute_top_impression_share_%": pct(k.get("metrics.search_absolute_top_impression_share")),
                "top_of_page_rate_%": pct(k.get("metrics.top_impression_percentage")),
                "absolute_top_rate_%": pct(k.get("metrics.absolute_top_impression_percentage")),
                "lost_to_rank_%": pct(k.get("metrics.search_rank_lost_impression_share")),
            })
        findings.sort(key=lambda f: (PRIORITY[f["priority"]], -f["_impact"]))
        for f in findings:
            del f["_impact"]
        return {
            "account": f"{self.acct.name} ({cid})", "currency": cur, "period": f"{self.start} to {self.end}",
            "cost_per_conversion_used": target, "compared_against": target_note,
            "summary": {"search_cost": round(cost, 2), "conversions": round(conv, 1),
                        "findings": {p: sum(f["priority"] == p for f in findings) for p in PRIORITY}},
            "actions": findings,
            "campaigns": campaigns,
            "keywords": keywords,
            "notes": self.notes + [
                "Google shows shares under 10% as 9.99% and over 90% as 90.01%.",
                "Competitor data (who you compete with, overlap, outranking) isn't in Google's API. Download Auction "
                "insights from Google Ads and pass it to auction_insights.",
            ],
            "glossary": GLOSSARY,
            "how_to_fix": "Each fix_with names a change tool and its arguments. Calling it only previews; show the "
                          "person, and apply with apply_change after they agree.",
        }


# --------------------------------------------------------------------- auction insights (from a file)

AI_COLUMNS = {
    "impression_share": ("impr. share", "impression share", "search impr. share"),
    "overlap_rate": ("overlap rate",),
    "position_above_rate": ("position above rate",),
    "top_of_page_rate": ("top of page rate", "top of the page rate"),
    "absolute_top_rate": ("abs. top of page rate", "absolute top of page rate", "abs. top of the page rate",
                          "absolute top of the page rate", "abs. top of page"),
    "outranking_share": ("outranking share",),
}
DOMAIN_HEADERS = ("display url domain", "display url", "domain", "competitor")
SEGMENT_HEADERS = ("campaign", "ad group", "keyword")
YOU = {"you", "your account", "(you)"}


def _share(v: str | None) -> float | None:
    s = str(v or "").strip().replace(",", ".")
    if not s or s in ("--", "-", " "):
        return None
    if s.startswith("<"):
        return 0.05
    if s.startswith(">"):
        return 0.95
    s = s.rstrip("%").strip()
    try:
        x = float(s)
    except ValueError:
        return None
    return x / 100 if x > 1 or str(v).strip().endswith("%") else x


def parse_auction_insights(text: str) -> list[dict[str, Any]]:
    """Google Ads' Auction insights download (CSV or tab separated, with title lines above the header)."""
    text = (text or "").lstrip("﻿")
    lines = [l for l in text.splitlines() if l.strip()]
    head = next((i for i, l in enumerate(lines) if any(h in l.lower() for h in DOMAIN_HEADERS)
                 and ("share" in l.lower() or "rate" in l.lower())), None)
    if head is None:
        raise AdsError("That doesn't look like a Google Ads Auction insights report: no 'Display URL domain' column "
                       "with share/rate columns. Download it from Google Ads > Insights and reports > Auction insights "
                       "(download icon > .csv).")
    sample = lines[head]
    delim = "\t" if sample.count("\t") >= sample.count(",") else ","
    reader = csv.reader(io.StringIO("\n".join(lines[head:])), delimiter=delim)
    header = [h.strip().lower() for h in next(reader)]
    idx: dict[str, int] = {}
    for i, h in enumerate(header):
        if "domain" not in idx and any(h == d or h.startswith(d) for d in DOMAIN_HEADERS):
            idx["domain"] = i
        for key, names in AI_COLUMNS.items():
            if key not in idx and any(h == n or h.startswith(n) for n in names):
                idx[key] = i
        for seg in SEGMENT_HEADERS:
            if h == seg and seg not in idx:
                idx[seg] = i
    rows = []
    for raw in reader:
        if not raw or len(raw) <= idx["domain"]:
            continue
        domain = raw[idx["domain"]].strip()
        if not domain or domain.lower().startswith("total"):
            continue
        row: dict[str, Any] = {"domain": domain, "is_you": domain.lower() in YOU}
        for seg in SEGMENT_HEADERS:
            if seg in idx and idx[seg] < len(raw):
                row[seg.replace(" ", "_")] = raw[idx[seg]].strip()
        for key in AI_COLUMNS:
            row[key] = _share(raw[idx[key]]) if key in idx and idx[key] < len(raw) else None
        rows.append(row)
    if not rows:
        raise AdsError("The Auction insights file has a header but no rows.")
    return rows


def auction_insights(text: str) -> dict[str, Any]:
    rows = parse_auction_insights(text)
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        key = " / ".join(r.get(s.replace(" ", "_")) or "" for s in SEGMENT_HEADERS if r.get(s.replace(" ", "_")))
        groups.setdefault(key or "all", []).append(r)
    out_groups = []
    findings: list[dict[str, Any]] = []
    for key, rs in groups.items():
        you = next((r for r in rs if r["is_you"]), None)
        comps = sorted((r for r in rs if not r["is_you"]), key=lambda r: -(r["impression_share"] or 0))
        my_is = (you or {}).get("impression_share")
        where = "" if key == "all" else f" ({key})"
        for c in comps:
            threat = (c["impression_share"] or 0) * (c["position_above_rate"] or 0)
            c["threat_score"] = round(threat * 100, 1)
            if my_is is not None and (c["impression_share"] or 0) > my_is:
                findings.append({"priority": "high" if (c["position_above_rate"] or 0) >= 0.5 else "medium",
                                 "competitor": c["domain"],
                                 "finding": f"{c['domain']} shows more often than you{where}: "
                                            f"{pct(c['impression_share'])}% vs your {pct(my_is)}%."
                                            + (f" It is above you {pct(c['position_above_rate'])}% of the time when "
                                               "you both show." if c["position_above_rate"] else ""),
                                 "action": "Check position_analysis: if you lose to budget, raise budget on converting "
                                           "campaigns; if you lose to rank, improve Quality Score or raise bids on your "
                                           "best keywords.",
                                 "_t": threat})
            elif (c["position_above_rate"] or 0) >= 0.5:
                findings.append({"priority": "medium", "competitor": c["domain"],
                                 "finding": f"{c['domain']} is above you {pct(c['position_above_rate'])}% of the time "
                                            f"when you both show{where}.",
                                 "action": "If top spots matter for this client, raise bids on your best keywords or "
                                           "improve ad quality; otherwise it can be cheaper to stay below them.",
                                 "_t": threat})
            if (c["overlap_rate"] or 0) >= 0.6 and (c["outranking_share"] or 1) < 0.3:
                findings.append({"priority": "low", "competitor": c["domain"],
                                 "finding": f"You meet {c['domain']} in {pct(c['overlap_rate'])}% of your auctions and "
                                            f"outrank them only {pct(c['outranking_share'])}% of the time{where}.",
                                 "action": "They are your main rival here. Look at their ads (Ads Transparency Center) "
                                           "and make your offer stand out.", "_t": threat / 2})
        out_groups.append({"segment": key, "you": you, "competitors": comps[:20]})
    findings.sort(key=lambda f: (PRIORITY[f["priority"]], -f["_t"]))
    for f in findings:
        del f["_t"]
    return {"segments": out_groups, "findings": findings[:30],
            "glossary": {
                "overlap_rate": "How often a competitor showed in the same auction as you.",
                "position_above_rate": "When you both showed, how often they were above you.",
                "outranking_share": "How often you were above them, or showed when they didn't.",
            }}
