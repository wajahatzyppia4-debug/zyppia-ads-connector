"""Analyst step 2: GA4 funnel leaks and the audiences that win those people back.

ga4_funnel_analysis counts the people who reached each step (e.g. view_item > add_to_cart >
begin_checkout > purchase), split by channel, device or landing page, and flags the segments that
drop off far more than the rest (e.g. "organic visitors add to cart but don't buy"). Each leak comes
with a ready audience for ga4_create_audience.

ga4_create_audience previews a GA4 audience (Admin API v1alpha) and, after apply_change, creates it.
When GA4 is linked to Google Ads with personalized ads on, the audience shows up in Google Ads (in
list_audiences) within about a day and can be used for remarketing. Undo archives it (GA4 audiences
can't be deleted).
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import Field

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .ads import AdsError
from .analytics import Analytics, _DATE_RE, report_rows
from .writes import PREVIEW, Change, Writer

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
ALPHA = "v1alpha/"
_EVENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")

FUNNELS = {
    "ecommerce": ["view_item", "add_to_cart", "begin_checkout", "purchase"],
    "lead": ["session_start", "form_start", "generate_lead"],
}
SEGMENTS = {
    "channel": "sessionDefaultChannelGroup",
    "source_medium": "sessionSourceMedium",
    "device": "deviceCategory",
    "landing_page": "landingPage",
    "country": "country",
    "campaign": "sessionCampaignName",
}
# The audience builder only understands these as user-level channel dimensions.
CHANNEL_DIMENSIONS = {"channel": "sessionDefaultChannelGroup", "first_channel": "firstUserDefaultChannelGroup"}

RECIPES: dict[str, dict[str, Any]] = {
    "cart_abandoners": {"include": ["add_to_cart"], "exclude": ["purchase"], "days": 30,
                        "about": "added a product to the cart but never bought"},
    "checkout_abandoners": {"include": ["begin_checkout"], "exclude": ["purchase"], "days": 30,
                            "about": "started checkout but never bought"},
    "product_viewers": {"include": ["view_item"], "exclude": ["add_to_cart", "purchase"], "days": 30,
                        "about": "looked at a product but didn't add it to the cart"},
    "past_buyers": {"include": ["purchase"], "exclude": [], "days": 540,
                    "about": "bought before (use to exclude from prospecting, or for repeat-purchase ads)"},
    "form_abandoners": {"include": ["form_start"], "exclude": ["generate_lead"], "days": 30,
                        "about": "started a form but didn't send it"},
    "leads": {"include": ["generate_lead"], "exclude": [], "days": 180,
              "about": "sent a lead form (exclude them from lead campaigns)"},
    "engaged_visitors": {"include": ["user_engagement"], "exclude": [], "days": 30,
                         "about": "spent time on the site"},
}


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def recipe_for(include_event: str, final_event: str) -> str | None:
    for name, r in RECIPES.items():
        if r["include"] == [include_event] and (final_event in r["exclude"] or not r["exclude"]):
            return name
    return None


def funnel_table(steps: list[str], overall: dict[str, int], by_seg: dict[str, dict[str, int]], min_users: int,
                 seg_label: str) -> dict[str, Any]:
    """Pure maths: rates per step, and the leaks (segments that drop off much more than average)."""
    def rates(counts: dict[str, int]) -> list[dict[str, Any]]:
        out = []
        for a, b in zip(steps, steps[1:]):
            ua, ub = counts.get(a, 0), counts.get(b, 0)
            out.append({"from": a, "to": b, "users_from": ua, "users_to": ub,
                        "continue_%": round(ub / ua * 100, 1) if ua else None,
                        "drop_off_%": round((1 - ub / ua) * 100, 1) if ua else None})
        return out

    avg = rates(overall)
    missing = [s for s in steps if not overall.get(s)]
    segments = []
    leaks = []
    for seg, counts in by_seg.items():
        r = rates(counts)
        first, last = counts.get(steps[0], 0), counts.get(steps[-1], 0)
        segments.append({seg_label: seg, "users": {s: counts.get(s, 0) for s in steps},
                         "end_to_end_%": round(last / first * 100, 2) if first else None, "steps": r})
        for step, base in zip(r, avg):
            if step["users_from"] < min_users or step["drop_off_%"] is None or base["drop_off_%"] is None:
                continue
            if step["to"] in missing:
                continue
            worse = step["drop_off_%"] - base["drop_off_%"]
            if worse >= 10 or step["drop_off_%"] >= 85:
                lost = step["users_from"] - step["users_to"]
                leaks.append({"segment": seg, "from": step["from"], "to": step["to"],
                              "drop_off_%": step["drop_off_%"], "average_drop_off_%": base["drop_off_%"],
                              "people_lost": lost, "_score": lost * (1 + max(worse, 0) / 100)})
    leaks.sort(key=lambda x: -x["_score"])
    for x in leaks:
        del x["_score"]
    return {"overall": avg, "missing_steps": missing, "segments": segments, "leaks": leaks}


def audience_body(name: str, description: str, include: list[str], exclude: list[str], days: int,
                  channel: str | None, channel_dimension: str) -> dict[str, Any]:
    """GA4 Admin API Audience: people who did any include event (in a session from the channel, if given),
    and never did any exclude event."""
    for ev in include + exclude:
        if not _EVENT_RE.match(ev):
            raise AdsError(f"'{ev}' isn't a GA4 event name (letters, numbers and _, e.g. add_to_cart).")
    if not include:
        raise AdsError("Give at least one event people must have done (include_events), or a recipe.")
    if not 1 <= days <= 540:
        raise AdsError("membership_days is 1 to 540.")
    groups: list[dict[str, Any]] = [{"orGroup": {"filterExpressions": [{"eventFilter": {"eventName": e}} for e in include]}}]
    if channel:
        groups.append({"orGroup": {"filterExpressions": [{"dimensionOrMetricFilter": {
            "fieldName": channel_dimension, "stringFilter": {"matchType": "EXACT", "value": channel}}}]}})
    clauses: list[dict[str, Any]] = [{"clauseType": "INCLUDE", "simpleFilter": {
        "scope": "AUDIENCE_FILTER_SCOPE_WITHIN_SAME_SESSION" if channel else "AUDIENCE_FILTER_SCOPE_ACROSS_ALL_SESSIONS",
        "filterExpression": {"andGroup": {"filterExpressions": groups}}}}]
    if exclude:
        clauses.append({"clauseType": "EXCLUDE", "simpleFilter": {
            "scope": "AUDIENCE_FILTER_SCOPE_ACROSS_ALL_SESSIONS",
            "filterExpression": {"andGroup": {"filterExpressions": [
                {"orGroup": {"filterExpressions": [{"eventFilter": {"eventName": e}} for e in exclude]}}]}}}})
    body: dict[str, Any] = {"displayName": name[:100], "description": description[:1000] or name,
                            "membershipDurationDays": days, "filterClauses": clauses}
    if exclude:
        body["exclusionDurationMode"] = "EXCLUDE_PERMANENTLY"
    return body


class Ga4Insights:
    def __init__(self, ga: Analytics):
        self.ga = ga
        self.apis = ga.apis

    def _counts(self, grt: str, pid: str, steps: list[str], dim: str | None, start: str, end: str,
                limit: int = 10000) -> list[dict[str, Any]]:
        dims = ([dim] if dim else []) + ["eventName"]
        body = {"dateRanges": [{"startDate": start, "endDate": end}],
                "dimensions": [{"name": d} for d in dims], "metrics": [{"name": "totalUsers"}],
                "dimensionFilter": {"filter": {"fieldName": "eventName", "inListFilter": {"values": steps}}},
                "limit": limit}
        return report_rows(self.apis.call(grt, "ga_data", "POST", f"v1beta/properties/{pid}:runReport", body=body))

    def funnel(self, grt: str, ref: str, a: dict[str, Any]) -> dict[str, Any]:
        pid = self.ga.property_id(grt, ref)
        steps = [s.strip() for s in (a.get("steps") or FUNNELS[a.get("funnel") or "ecommerce"]) if s.strip()]
        if len(steps) < 2 or len(steps) > 8:
            raise AdsError("A funnel needs 2 to 8 steps (GA4 event names in order).")
        for s in steps:
            if not _EVENT_RE.match(s):
                raise AdsError(f"'{s}' isn't a GA4 event name.")
        start, end = a.get("start_date") or "28daysAgo", a.get("end_date") or "yesterday"
        for d in (start, end):
            if not _DATE_RE.match(d):
                raise AdsError("Dates are YYYY-MM-DD, today, yesterday or NdaysAgo (e.g. 28daysAgo).")
        seg_key = a.get("split_by") or "channel"
        dim = SEGMENTS[seg_key]
        overall = {r["eventName"]: int(r.get("totalUsers") or 0) for r in self._counts(grt, pid, steps, None, start, end)}
        by_seg: dict[str, dict[str, int]] = {}
        for r in self._counts(grt, pid, steps, dim, start, end):
            by_seg.setdefault(r.get(dim) or "(not set)", {})[r["eventName"]] = int(r.get("totalUsers") or 0)
        by_seg = dict(sorted(by_seg.items(), key=lambda kv: -kv[1].get(steps[0], 0))[: a.get("max_segments") or 25])
        t = funnel_table(steps, overall, by_seg, a.get("min_users") or 30, seg_key)

        problems = []
        if t["missing_steps"]:
            problems.append(f"GA4 has no '{', '.join(t['missing_steps'])}' events in this period. Either nobody got "
                            "that far, or the site doesn't send them (check with ga4_check_event and check_site_tags). "
                            "Fix tracking first: every analysis after this step is blind.")
        suggestions = []
        final = steps[-1]
        for leak in t["leaks"][:8]:
            recipe = recipe_for(leak["from"], final)
            include, exclude = [leak["from"]], [final] if final != leak["from"] else []
            seg = leak["segment"]
            channel = seg if seg_key == "channel" else None
            name = f"{seg} - {leak['from']} no {final}" if channel else f"{leak['from']} no {final}"
            args: dict[str, Any] = {"property": pid, "name": name, "membership_days": 30}
            if recipe:
                args["recipe"] = recipe
            else:
                args.update(include_events=include, exclude_events=exclude)
            if channel:
                args["channel"] = channel
            if any(s["audience"]["arguments"]["name"] == name for s in suggestions):
                continue
            suggestions.append({
                "leak": f"{seg}: {leak['drop_off_%']}% of people who did {leak['from']} didn't do {leak['to']} "
                        f"(site average {leak['average_drop_off_%']}%), {leak['people_lost']} people lost.",
                "why_it_matters": "These people already showed buying intent; winning them back is usually the "
                                  "cheapest conversion you can buy.",
                "audience": {"tool": "ga4_create_audience", "arguments": args},
                "then": "Once it has 100+ people (Display/YouTube/PMax) or 1,000+ (Search), use it in "
                        "create_remarketing_campaign, or as an audience signal in Performance Max (set_pmax_signals). "
                        "Also fix the page where they drop: check the landing page, prices, delivery costs and checkout.",
            })
        if seg_key != "channel":
            for s in suggestions:
                s["note"] = "Audiences can only filter by channel here; this one covers all channels."
        out = {"property_id": pid, "period": f"{start} to {end}", "steps": steps, "split_by": seg_key,
               "overall": t["overall"], "leaks": t["leaks"][:15], "suggested_audiences": suggestions,
               "segments": t["segments"], "problems": problems,
               "how_counted": "People (users) who did each event in the period, not in strict order: a quick funnel "
                              "that's close enough to find leaks."}
        if not t["leaks"] and not problems:
            out["result"] = "No segment drops off much more than the site average. The funnel looks even."
        return out

    def list_audiences(self, grt: str, ref: str) -> dict[str, Any]:
        pid = self.ga.property_id(grt, ref)
        items = self.apis.list_all(grt, "ga_admin", f"{ALPHA}properties/{pid}/audiences", "audiences")
        return {"property_id": pid, "audiences": [{
            "name": x.get("displayName"), "id": (x.get("name") or "").split("/")[-1], "description": x.get("description"),
            "membership_days": x.get("membershipDurationDays"), "ads_personalization": x.get("adsPersonalizationEnabled"),
            "created": x.get("createTime")} for x in items],
            "tip": "GA4 audiences reach Google Ads (list_audiences there) when the property is linked with personalized "
                   "ads on. GA4's built-in 'All Users' and 'Purchasers' audiences are listed too."}

    def create_audience(self, grt: str, ref: str, a: dict[str, Any]) -> Change:
        pid = self.ga.property_id(grt, ref)
        recipe = RECIPES.get(a.get("recipe") or "") if a.get("recipe") else None
        if a.get("recipe") and not recipe:
            raise AdsError(f"Unknown recipe '{a['recipe']}'. Use one of: {', '.join(RECIPES)}.")
        include = list(a.get("include_events") or (recipe or {}).get("include") or [])
        exclude = list(a.get("exclude_events") if a.get("exclude_events") is not None else (recipe or {}).get("exclude") or [])
        days = int(a.get("membership_days") or (recipe or {}).get("days") or 30)
        channel = (a.get("channel") or "").strip() or None
        dim = CHANNEL_DIMENSIONS[a.get("channel_type") or "channel"]
        about = (recipe or {}).get("about") or ("did " + " or ".join(include)
                                                + (f" but never {' or '.join(exclude)}" if exclude else ""))
        name = " ".join(str(a.get("name") or "").split()) or (
            (f"{channel} - " if channel else "") + (a.get("recipe") or "_".join(include)).replace("_", " ").title())
        desc = f"People who {about}" + (f", in a visit from {channel}" if channel else "") + f". Kept {days} days."
        existing = self.apis.list_all(grt, "ga_admin", f"{ALPHA}properties/{pid}/audiences", "audiences")
        if any((x.get("displayName") or "").lower() == name.lower() for x in existing):
            raise AdsError(f"GA4 property {pid} already has an audience called '{name}'. Use it, or pick another name.")
        body = audience_body(name, desc, include, exclude, days, channel, dim)
        ch = Change(None, f"Create GA4 audience '{name}'", where=f"Google Analytics property {pid}")
        ch.lines.append(f"new audience '{name}': {desc}")
        ch.gtm.append({"a": "ga_admin", "m": "POST", "p": f"{ALPHA}properties/{pid}/audiences", "b": body,
                       "s": "audience", "f": "name", "d": f"create GA4 audience '{name}'",
                       "u": {"a": "ga_admin", "m": "POST", "p": ALPHA + "${audience}:archive", "b": {},
                             "d": f"archive GA4 audience '{name}'"}})
        links = self.ga.ads_links(grt, pid)
        if not links:
            ch.warnings.append("This GA4 property isn't linked to Google Ads, so the audience won't reach Ads. Link it "
                               "first with ga4_link_google_ads (personalized ads on).")
        elif not any(l.get("adsPersonalizationEnabled") for l in links):
            ch.warnings.append("The Google Ads link has personalized ads turned off, so this audience can't be used for "
                               "remarketing until that's turned on.")
        ch.warnings.append("The audience fills from now on (GA4 may add some people from the last 30 days). It shows "
                           "up in Google Ads within about 24-48 hours; check with list_audiences.")
        ch.warnings.append("To serve ads it needs 100+ active people for Display, YouTube and Performance Max, and "
                           "1,000+ for Search.")
        ch.warnings.append("GA4 audience rules can't be edited after creation, only archived (undo archives it).")
        return ch


Property = Annotated[str, Field(description="GA4 property: its ID (a number from ga4_list_properties) or exact name.")]


def register_ga4_insight_tools(mcp: FastMCP, w: Writer, ga: Analytics) -> Ga4Insights:
    gi = Ga4Insights(ga)

    @mcp.tool(annotations=READ_ONLY)
    async def ga4_funnel_analysis(
        property: Property,
        funnel: Annotated[Literal["ecommerce", "lead"], Field(description=(
            "ecommerce: view_item > add_to_cart > begin_checkout > purchase. lead: session_start > form_start > "
            "generate_lead. Or give your own steps."))] = "ecommerce",
        steps: Annotated[list[str] | None, Field(description="Your own funnel: 2-8 GA4 event names in order.")] = None,
        split_by: Annotated[Literal["channel", "source_medium", "device", "landing_page", "country", "campaign"],
                            Field(description="How to split people: channel = Organic Search, Paid Search, Direct...")] = "channel",
        start_date: Annotated[str, Field(description="YYYY-MM-DD, or NdaysAgo / yesterday / today.")] = "28daysAgo",
        end_date: str = "yesterday",
        min_users: Annotated[int, Field(ge=1, description="Ignore segments smaller than this at a step.")] = 30,
    ) -> dict[str, Any]:
        """Find where people drop out of the buying (or lead) journey in GA4, split by channel, device, landing page,
        and so on. Flags segments that drop off much more than average (e.g. 'Organic Search visitors add to cart but
        don't buy') and suggests a ready GA4 audience for each, to win them back with remarketing."""
        a = dict(funnel=funnel, steps=steps, split_by=split_by, start_date=start_date, end_date=end_date,
                 min_users=min_users)
        return await w.run("ga4_funnel_analysis", None, lambda user, grt: gi.funnel(grt, property, a))

    @mcp.tool(annotations=READ_ONLY)
    async def ga4_list_audiences(property: Property) -> dict[str, Any]:
        """List the audiences in a GA4 property."""
        return await w.run("ga4_list_audiences", None, lambda user, grt: gi.list_audiences(grt, property))

    @mcp.tool(annotations=PREVIEW)
    async def ga4_create_audience(
        property: Property,
        recipe: Annotated[Literal[tuple(RECIPES)] | None, Field(description=(  # type: ignore[valid-type]
            "Ready audience: cart_abandoners, checkout_abandoners, product_viewers, past_buyers, form_abandoners, "
            "leads, engaged_visitors. Or give include_events / exclude_events."))] = None,
        name: Annotated[str | None, Field(description="Audience name. Default: made from the recipe and channel.")] = None,
        include_events: Annotated[list[str] | None, Field(description="People who did any of these events.")] = None,
        exclude_events: Annotated[list[str] | None, Field(description="...and never did any of these.")] = None,
        channel: Annotated[str | None, Field(description=(
            "Only people who did it in a visit from this channel, exactly as GA4 names it: Organic Search, Paid Search, "
            "Direct, Organic Social, Paid Social, Email, Referral, Cross-network, Display, Organic Shopping."))] = None,
        channel_type: Annotated[Literal["channel", "first_channel"], Field(description=(
            "channel: the visit's channel. first_channel: the channel that first brought them."))] = "channel",
        membership_days: Annotated[int | None, Field(ge=1, le=540, description="How long people stay in it.")] = None,
    ) -> dict[str, Any]:
        """Preview creating a GA4 audience, e.g. organic visitors who added to cart but didn't buy. After apply_change
        it fills automatically and, with GA4 linked to Google Ads, can be used for remarketing. Undo archives it."""
        a = dict(recipe=recipe, name=name, include_events=include_events, exclude_events=exclude_events,
                 channel=channel, channel_type=channel_type, membership_days=membership_days)
        return await w.run("ga4_create_audience", None,
                           lambda user, grt: w.preview(user, grt, gi.create_audience(grt, property, a)))

    return gi
