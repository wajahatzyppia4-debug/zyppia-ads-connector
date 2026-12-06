"""Zyppia Google Ads connector: an MCP server for Claude.

Phase 1: accounts, reports (GAQL), keyword ideas, change history (read-only).
Phase 2: changes, always previewed first and applied with apply_change (see writes.py).
Phase 3: health check, extensions, undo (assets.py, health.py).
Phase 4: conversion actions and Google Tag Manager (conversions.py, gtm.py).
Phase 5: Google Analytics 4, Search Console, Merchant Center and website tag checks
(analytics.py, search_console.py, merchant.py, sitetags.py, google_apis.py).
Phase 6: Google Business Profile and free geo-grid local rank tracking (gbp.py, ranktrack.py).
Analyst: position analysis, auction insights, GA4 funnel and audiences, analyst report, keyword research
(positions.py, ga4_insights.py, analyst.py).
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, timedelta
from typing import Annotated, Any, Literal

import anyio
from google.ads.googleads.errors import GoogleAdsException
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .ads import AdsError, AdsGateway, describe_ads_exception, pretty_id
from .auth import GoogleBackedOAuthProvider
from .config import Settings, load_settings
from . import research
from .assets import register_extra_tools
from .audiences import register_audience_tools
from .conversions import register_conversion_tools
from .display import register_display_tools
from .gtm import register_gtm_tools
from .analytics import register_analytics_tools
from .analyst import register_analyst_tools
from .ga4_insights import register_ga4_insight_tools
from .google_apis import GoogleApis
from .gbp import register_gbp_tools
from .merchant import register_merchant_tools
from .ranktrack import register_rank_tools
from .search_console import register_search_console_tools
from .seo import register_seo_tools
from .seo_content import register_content_tools
from .seo_keywords import register_keyword_tools
from .seo_links import register_link_tools
from .seo_ai import register_ai_tools
from .wordpress import register_wordpress_tools
from .sitetags import register_site_tag_tools
from .health import HealthCheck
from .pmax import register_pmax_tools
from .writes import register_write_tools

log = logging.getLogger("zyppia")
audit = logging.getLogger("zyppia.audit")

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)

ADS_INSTRUCTIONS = """\
Zyppia's Google Ads connector. It works on every Google Ads account the signed-in
person can access: client accounts under Zyppia's manager (MCC) account and accounts
where their login was added directly.

Start with list_accounts to find the customer ID for a client. Money values are in
each account's own currency (shown in list_accounts); fields ending in _micros are
also given in normal units without the suffix, and average_cpc / cost_per_conversion
are already in normal units.

Making changes always takes two steps:
1. Call a change tool (set_status, update_budget, add_keywords, create_search_campaign,
   ...). It only previews: Google checks the change and nothing is modified.
2. Show the person exactly what will change, in plain words, and ask them to confirm.
   Only after a clear yes, call apply_change with the confirm_token. If the preview
   lists needs_extra_confirmation, name those items and get an explicit yes before
   passing confirm_large_change=true. Never apply a change the person hasn't seen.

apply_change returns an undo_token: undo_change(undo_token) previews reversing it (7 days).
For the same change across several accounts, preview each, get one yes, then use apply_changes.

For "how is this account doing" or "what should we do next", run analyst_report (add the client's
ga4_property and site for GA4 funnel and Search Console data); account_health_check is the Ads-only audit.
position_analysis is the technical check of impression share, top of page and absolute top rates, and
lost to budget vs ad rank: it says whether to change the budget, the bids/target, or the keywords and ads.
Competitor data (overlap, outranking) isn't in Google's API: ask the person to download Auction insights
(.csv) from Google Ads and pass its contents to auction_insights. ga4_funnel_analysis finds where people drop
out (e.g. Organic Search visitors who add to cart but don't buy) and suggests a GA4 audience;
ga4_create_audience makes it (preview -> apply_change), and once it reaches Google Ads (list_audiences, about
a day) use it for remarketing. keyword_research merges Keyword Planner, Search Console and the account's
converting search terms. To build a campaign from a client's site, start with website_to_campaign_plan.

New campaigns are created PAUSED. Prefer pausing over removing. IDs for ads and
keywords are 'adGroupId~id' (both are columns in performance_report rows).

Conversion tracking: list_conversion_actions shows each conversion action, its problems
and its Tag Manager IDs; create_/update_/remove_conversion_action change them. Google Tag
Manager: gtm_list_containers, then gtm_workspace to see tags, triggers and variables;
gtm_tag / gtm_trigger / gtm_variable change them and gtm_publish puts the workspace live.
To track a new website conversion end to end (Google Ads conversion action + GTM trigger,
tag, Conversion Linker), use setup_conversion_tracking; with conversion_action_id it reads the existing
action's conversion ID and label from Google, so never ask the person to paste a label. Calls from the website
(WEBSITE_CALL) get a 'calls_from_website' tag on All Pages with the site's phone_number. set_call_reporting turns
the account's call reporting on or off. Tag Manager changes use the same
preview -> apply_change -> undo_change steps. If a Tag Manager tool says the sign-in lacks
Tag Manager access, tell the person to reconnect the connector and tick the Tag Manager boxes.

Other campaign types: create_pmax_campaign (Performance Max: one campaign on Search, YouTube,
Display, Gmail, Discover and Maps from headlines, descriptions, images, logos and videos; add a
merchant_center_id for Shopping products), then list_asset_groups, create_asset_group,
update_asset_group, set_pmax_signals and set_pmax_listing_groups. create_display_campaign and
create_responsive_display_ad make image ads on websites and apps; update_display_targeting changes
who sees them. Remarketing: list_audiences, create_remarketing_list (website visitors), then
create_remarketing_campaign, update_audience_targeting (Search or Display), or a PMax audience
signal. find_audience_segments finds interest, in-market, topic and custom audience IDs. Images
are public https addresses (or existing image asset IDs); if the person has none, ask for them.

Google Analytics 4: ga4_list_properties, ga4_property (streams, G- IDs, key events, Ads links),
ga4_report, ga4_check_event (live: did a test conversion arrive?). ga4_create_property,
ga4_key_event and ga4_link_google_ads change setup (preview -> apply_change, like everything else).
Website tags: tag_install_code makes the code for a developer; check_site_tags reads a live site and
finds missing or doubled tags. Search Console: gsc_list_sites, gsc_search_queries (the real searches
bringing visitors, with keyword opportunities; use it for keyword research while Keyword Planner
needs Basic access), gsc_inspect_url, gsc_sitemaps. Merchant Center (online shops):
merchant_list_accounts, merchant_products (approval status and problems), merchant_report,
merchant_product_override (changes a product without touching the shop's feed). If a tool says the
sign-in lacks a service, tell the person to reconnect the connector and tick every box. If it says an
API is turned off, tell them to run the update script or enable it at the link given.
"""

GMB_INSTRUCTIONS = """\
Zyppia's Google Business Profile connector: client listings on Google Search and Maps, and free local
rank tracking. It works on every profile the signed-in person is an Owner or Manager of.

Making changes always takes two steps: a change tool only previews it. Show the person exactly what will
change, and only after a clear yes call apply_change with the confirm_token. apply_change returns an
undo_token: undo_change(undo_token) previews reversing it (7 days).

Google Business Profile (the listing on Search and Maps): gbp_list_locations, gbp_profile_audit (0-100
score and fixes), gbp_reviews, gbp_posts, gbp_insights (views, calls, website clicks, directions, search
keywords). Changes, previewed like everything else: gbp_reply_review, gbp_create_post, gbp_delete_post,
gbp_add_photo, gbp_update_profile (description, website, phone, hours, categories), gbp_advanced_change.
Write review replies in the business's voice and never repeat a customer's personal details.
Local rank tracking (free): rank_grid_scan gives a geo-grid of where a business ranks for each keyword
around it, its share of the 3-pack and the competitors ahead; show the grid as a heatmap. It works for any
business: rank_find_business finds a place ID for a prospect or competitor.
"""

SEO_INSTRUCTIONS = """\
Zyppia's SEO connector: Search Console, Google Analytics 4, on-page and AI-search audits and content planning for
client websites, ending in a ranked to-do list, plus safe changes to connected WordPress sites.

Start with seo_list_sites: every Search Console site the signed-in person can see, matched to its GA4 property.
For "what should we do next" on a site, run seo_action_plan (add the GA4 property to weight pages that convert):
it combines the tools below into one list ranked by impact and effort. Present it as a short plan, not raw rows.

Search Console: gsc_search_queries (clicks, impressions, CTR, position by query, page, country, device or date),
gsc_trends (searches or pages gaining impressions, new, losing clicks, lost; vs the previous period or last year),
gsc_striking_distance (searches at positions 4-20: quickest wins), gsc_cannibalisation (own pages competing),
gsc_index_audit (indexed or not and why, for a sample of pages; Google allows about 2,000 inspections a day),
gsc_inspect_url, gsc_sitemaps, gsc_list_sites. Data ends 3 days ago.
GA4: ga4_seo_report (organic landing pages, conversions, declining pages), ga4_ai_referrals (visits from ChatGPT,
Perplexity, Gemini, Copilot, Claude), ga4_page_value (Search Console + GA4 per page: the money pages to push),
ga4_report (any GA4 report), ga4_list_properties.
On-page, any CMS: site_crawl (crawl like Google and list issues by severity, plus robots.txt access for search and
AI crawlers), page_audit (one page against its target search, with searches it shows for but doesn't cover),
cwv_report (Core Web Vitals from PageSpeed Insights), ai_readiness_audit (how ready the site is to be found and
quoted by ChatGPT search, AI Overviews, Perplexity and Copilot).
Keyword gaps: keyword_gaps finds searches a page already shows for whose exact words aren't on it (or not in its
title/headings) and where to add each, word for word; often the quickest win. seo_playbook lists the techniques to
follow, in order of work; use them when advising.
Content: content_gaps (searches the site shows for but no page answers well), content_brief (outline, questions and
terms for one topic, then write the draft), internal_link_suggestions (sentences to turn into internal links).

AI search and Google updates: ai_visibility_check (asks Gemini with Google Search, ChatGPT and Perplexity, each when its
key is set up, the site's searches and reports whether it is cited or named and which sites are cited instead; a
sample, not a ranking), algo_updates (Google's confirmed core and spam updates over the site's clicks, before vs after,
with the pages that lost and gained; show as a chart with the updates marked), seo_forecast (3-12 month clicks
estimate with a range and a quick-wins line; always call it an estimate, never a prediction).

Backlinks, from free data (no backlink index): link_prospects (resource pages, 'write for us' pages, niche and
local directories, 'best ...' round-ups, found by web search and checked), unlinked_mentions (pages naming the brand
without a link: easiest wins), broken_link_opportunities (dead links on others' resource pages this site could
replace), free_link_sources (profiles, review sites, journalist requests, partners, local directories),
outreach_draft (an email draft for a person to send; nothing is ever sent) and link_check (did the link go live).
Never suggest buying links or link schemes. Each search tool uses a few of the ~1,000 free monthly searches.

WordPress (sites listed by wp_list_sites; any other CMS gets the audit and a fix list instead). To connect a site, use
wp_connect_site and give the person its link: they click Approve in WordPress (never ask for a password). wp_get_page,
wp_update_seo (SEO title, meta description, focus keyword, canonical, noindex in Yoast or Rank Math),
wp_edit_content (exact find-and-replace, or sections added at the start or end), wp_add_internal_links,
wp_set_schema (JSON-LD), wp_create_draft (new posts and pages, always drafts). These work on posts, pages, products
and category/tag pages (WooCommerce product categories: the description is the editable text). Every change tool only previews: show
the person exactly what will change and only after a clear yes call apply_change with the confirm_token (with
confirm_large_change=true only after they agreed to the flagged items). apply_change returns an undo_token:
undo_change(undo_token) previews putting it back (7 days). Never publish, and never change a page the person
hasn't seen the preview for. Write content in the business's own voice with real specifics, not filler.

Be honest about certainty: extra-click numbers are estimates from typical click rates by position, and no tool can
guarantee rankings in Google, AI Overviews or ChatGPT. If a tool says the sign-in lacks Search Console or Analytics,
tell the person to reconnect the connector and tick every box.
"""

DATE_PRESETS = Literal[
    "TODAY", "YESTERDAY", "LAST_7_DAYS", "LAST_14_DAYS", "LAST_30_DAYS",
    "THIS_MONTH", "LAST_MONTH", "THIS_WEEK_MON_TODAY", "LAST_WEEK_MON_SUN",
]

LEVELS = {
    "account": ("customer", ["customer.descriptive_name"], None),
    "campaign": (
        "campaign",
        ["campaign.id", "campaign.name", "campaign.status", "campaign.advertising_channel_type",
         "campaign.bidding_strategy_type", "campaign_budget.amount_micros"],
        "campaign.status != 'REMOVED'",
    ),
    "ad_group": (
        "ad_group",
        ["campaign.id", "campaign.name", "ad_group.id", "ad_group.name", "ad_group.status", "ad_group.cpc_bid_micros"],
        "ad_group.status != 'REMOVED'",
    ),
    "keyword": (
        "keyword_view",
        ["campaign.id", "campaign.name", "ad_group.id", "ad_group.name", "ad_group_criterion.criterion_id",
         "ad_group_criterion.keyword.text", "ad_group_criterion.keyword.match_type", "ad_group_criterion.status",
         "ad_group_criterion.effective_cpc_bid_micros", "ad_group_criterion.quality_info.quality_score"],
        "ad_group_criterion.status != 'REMOVED'",
    ),
    "search_term": (
        "search_term_view",
        ["campaign.id", "campaign.name", "ad_group.id", "ad_group.name", "search_term_view.search_term",
         "search_term_view.status"],
        None,
    ),
    "ad": (
        "ad_group_ad",
        ["campaign.id", "campaign.name", "ad_group.id", "ad_group.name", "ad_group_ad.ad.id", "ad_group_ad.ad.type",
         "ad_group_ad.status", "ad_group_ad.ad.final_urls"],
        "ad_group_ad.status != 'REMOVED'",
    ),
}
METRICS = [
    "metrics.impressions", "metrics.clicks", "metrics.ctr", "metrics.average_cpc",
    "metrics.cost_micros", "metrics.conversions", "metrics.conversions_value",
    "metrics.cost_per_conversion",
]

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _user() -> tuple[str, str]:
    tok = get_access_token()
    grt = getattr(tok, "google_refresh_token", None)
    if tok is None or not grt:
        raise AdsError("Not signed in. Reconnect this connector in Claude's settings.")
    return tok.subject or "unknown", grt


def build_server(settings: Settings) -> FastMCP:
    provider = GoogleBackedOAuthProvider(settings)
    ads = AdsGateway(settings)

    gmb = settings.connector == "gmb"
    seo = settings.connector == "seo"
    mcp = FastMCP(
        "Zyppia GMB" if gmb else "Zyppia SEO" if seo else "Zyppia Google Ads",
        instructions=GMB_INSTRUCTIONS if gmb else SEO_INSTRUCTIONS if seo else ADS_INSTRUCTIONS,
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=settings.public_url,
            resource_server_url=settings.public_url + "/mcp",
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=["ads"], default_scopes=["ads"]
            ),
            revocation_options=RevocationOptions(enabled=True),
            validate_token_resource=False,
        ),
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8080")),
        stateless_http=True,
        json_response=True,
    )

    async def run(tool: str, customer_id: str | None, fn):
        """Run a blocking Google Ads call in a worker thread with uniform errors and audit."""
        user, grt = _user()
        audit.info(json.dumps({"event": "tool", "tool": tool, "user": user, "customer_id": customer_id}))
        try:
            return await anyio.to_thread.run_sync(lambda: fn(user, grt))
        except AdsError as e:
            raise ValueError(str(e)) from None
        except GoogleAdsException as e:
            log.warning("ads error tool=%s %s", tool, describe_ads_exception(e))
            raise ValueError(describe_ads_exception(e)) from None

    if gmb:
        _register_gmb_tools(mcp, settings, ads, provider, run)
        return _finish(mcp, provider, ads)
    if seo:
        _register_seo_tools(mcp, settings, ads, provider, run)
        return _finish(mcp, provider, ads)

    # ---------------------------------------------------------------- accounts

    @mcp.tool(annotations=READ_ONLY)
    async def list_accounts(
        refresh: Annotated[bool, Field(description="Re-read the account list from Google instead of the 10-minute cache.")] = False,
    ) -> dict[str, Any]:
        """List every Google Ads account you can work on: clients under the MCC and accounts
        your login was added to directly. Returns customer IDs, names, currency and how each is accessed."""

        def go(user, grt):
            accts = ads.accounts(user, grt, refresh=refresh)
            items = sorted((a.as_dict() for a in accts.values()), key=lambda d: (d["is_manager"], d["name"].lower()))
            return {"signed_in_as": user, "count": len(items), "accounts": items}

        return await run("list_accounts", None, go)

    # ---------------------------------------------------------------- reports

    @mcp.tool(annotations=READ_ONLY)
    async def run_gaql(
        customer_id: Annotated[str, Field(description="Client account ID, e.g. 399-355-6480")],
        query: Annotated[str, Field(description="A Google Ads Query Language SELECT statement.")],
        max_rows: Annotated[int, Field(ge=1, le=5000)] = 500,
    ) -> dict[str, Any]:
        """Run any read-only Google Ads Query Language (GAQL) report on one account.
        Use for anything the ready-made performance_report doesn't cover."""
        if not query.strip().lower().startswith("select"):
            raise ValueError("Only SELECT queries are allowed.")

        def go(user, grt):
            acct = ads.account(user, grt, customer_id)
            rows, truncated = ads.search(grt, acct, query, max_rows)
            return {
                "account": acct.name, "customer_id": pretty_id(acct.customer_id), "currency": acct.currency,
                "row_count": len(rows), "truncated": truncated, "rows": rows,
            }

        return await run("run_gaql", customer_id, go)

    @mcp.tool(annotations=READ_ONLY)
    async def performance_report(
        customer_id: Annotated[str, Field(description="Client account ID, e.g. 399-355-6480")],
        level: Annotated[
            Literal["account", "campaign", "ad_group", "keyword", "search_term", "ad"],
            Field(description="What each row is."),
        ] = "campaign",
        date_range: Annotated[DATE_PRESETS | None, Field(description="Preset range. Ignored if start_date/end_date given.")] = "LAST_30_DAYS",
        start_date: Annotated[str | None, Field(description="YYYY-MM-DD")] = None,
        end_date: Annotated[str | None, Field(description="YYYY-MM-DD")] = None,
        by_day: Annotated[bool, Field(description="Split rows by date.")] = False,
        campaign_id: Annotated[str | None, Field(description="Only this campaign.")] = None,
        max_rows: Annotated[int, Field(ge=1, le=5000)] = 200,
    ) -> dict[str, Any]:
        """Performance report (impressions, clicks, CTR, avg CPC, cost, conversions, value, cost/conv)
        for one account at the chosen level, sorted by cost."""
        resource, fields, where = LEVELS[level]
        sel = list(fields) + METRICS + (["segments.date"] if by_day else [])
        if start_date or end_date:
            if not (start_date and end_date and _DATE_RE.match(start_date) and _DATE_RE.match(end_date)):
                raise ValueError("Give both start_date and end_date as YYYY-MM-DD.")
            date_clause = f"segments.date BETWEEN '{start_date}' AND '{end_date}'"
        else:
            date_clause = f"segments.date DURING {date_range or 'LAST_30_DAYS'}"
        conds = [date_clause] + ([where] if where else [])
        if campaign_id:
            conds.append(f"campaign.id = {int(re.sub(r'[^0-9]', '', campaign_id))}")
        if level != "account":
            conds.append("metrics.impressions > 0")
        q = f"SELECT {', '.join(sel)} FROM {resource} WHERE {' AND '.join(conds)} ORDER BY metrics.cost_micros DESC"

        def go(user, grt):
            acct = ads.account(user, grt, customer_id)
            rows, truncated = ads.search(grt, acct, q, max_rows)
            return {
                "account": acct.name, "customer_id": pretty_id(acct.customer_id), "currency": acct.currency,
                "level": level, "period": date_clause.replace("segments.date ", ""),
                "row_count": len(rows), "truncated": truncated, "rows": rows,
            }

        return await run("performance_report", customer_id, go)

    @mcp.tool(annotations=READ_ONLY)
    async def change_history(
        customer_id: Annotated[str, Field(description="Client account ID")],
        days: Annotated[int, Field(ge=1, le=29, description="How many days back (max 29).")] = 7,
        max_rows: Annotated[int, Field(ge=1, le=1000)] = 100,
    ) -> dict[str, Any]:
        """Who changed what in an account recently (from Google's change history), newest first."""
        start = (date.today() - timedelta(days=days)).isoformat()
        end = (date.today() + timedelta(days=1)).isoformat()
        q = (
            "SELECT change_event.change_date_time, change_event.user_email, change_event.client_type, "
            "change_event.change_resource_type, change_event.resource_change_operation, "
            "change_event.changed_fields, campaign.name, ad_group.name FROM change_event "
            f"WHERE change_event.change_date_time >= '{start}' AND change_event.change_date_time <= '{end}' "
            f"ORDER BY change_event.change_date_time DESC LIMIT {max_rows}"
        )

        def go(user, grt):
            acct = ads.account(user, grt, customer_id)
            rows, _ = ads.search(grt, acct, q, max_rows)
            return {"account": acct.name, "customer_id": pretty_id(acct.customer_id), "rows": rows}

        return await run("change_history", customer_id, go)

    # ---------------------------------------------------------------- keyword research

    @mcp.tool(annotations=READ_ONLY)
    async def find_locations(
        customer_id: Annotated[str, Field(description="Any account ID you can access (used for the API call).")],
        names: Annotated[list[str], Field(description="Place names, e.g. ['Dubai', 'Pakistan'].")],
        country_code: Annotated[str | None, Field(description="Optional 2-letter country to narrow results, e.g. AE")] = None,
    ) -> dict[str, Any]:
        """Look up Google location IDs (for keyword_ideas and targeting) from place names."""

        def go(user, grt):
            acct = ads.account(user, grt, customer_id)
            client = ads.client(grt, acct.login_customer_id)
            svc = client.get_service("GeoTargetConstantService")
            req = client.get_type("SuggestGeoTargetConstantsRequest")
            req.locale = "en"
            if country_code:
                req.country_code = country_code.upper()
            req.location_names.names.extend(names)
            resp = svc.suggest_geo_target_constants(request=req)
            out = []
            for s in resp.geo_target_constant_suggestions:
                g = s.geo_target_constant
                out.append({
                    "location_id": str(g.id), "name": g.name, "canonical_name": g.canonical_name,
                    "type": g.target_type, "country": g.country_code, "reach": s.reach,
                })
            return {"locations": out}

        return await run("find_locations", customer_id, go)

    @mcp.tool(annotations=READ_ONLY)
    async def keyword_ideas(
        customer_id: Annotated[str, Field(description="Client account ID the research is for.")],
        seed_keywords: Annotated[list[str] | None, Field(description="Up to 20 starting keywords.")] = None,
        page_url: Annotated[str | None, Field(description="A web page to pull ideas from.")] = None,
        location_ids: Annotated[list[str] | None, Field(description="Location IDs from find_locations. Empty = all locations.")] = None,
        language_id: Annotated[str, Field(description="Language constant ID. 1000 = English, 1019 = Arabic, 1041 = Urdu.")] = "1000",
        include_search_partners: bool = False,
        max_ideas: Annotated[int, Field(ge=1, le=1000)] = 100,
    ) -> dict[str, Any]:
        """Keyword Planner ideas: average monthly searches, competition, and top-of-page bid range
        (in the account's currency) for keywords related to seed words and/or a page URL."""
        if not seed_keywords and not page_url:
            raise ValueError("Give seed_keywords, page_url, or both.")

        def go(user, grt):
            acct = ads.account(user, grt, customer_id)
            ideas = research.keyword_ideas(ads, grt, acct, seed_keywords, page_url, location_ids, language_id,
                                           include_search_partners, max_ideas)
            return {"account": acct.name, "currency": acct.currency, "count": len(ideas), "ideas": ideas}

        return await run("keyword_ideas", customer_id, go)

    # ---------------------------------------------------------------- changes (phase 2)

    mcp.zyppia_writer = register_write_tools(mcp, settings, ads, provider.sealer, run)
    register_extra_tools(mcp, mcp.zyppia_writer)

    # ---------------------------------------------------------------- phase 4: conversions and Tag Manager

    conv = register_conversion_tools(mcp, mcp.zyppia_writer)
    mcp.zyppia_gtm = register_gtm_tools(mcp, mcp.zyppia_writer, conv)
    # Phase 5: Performance Max, Display and remarketing.
    audiences = register_audience_tools(mcp, mcp.zyppia_writer)
    register_display_tools(mcp, mcp.zyppia_writer, audiences)
    register_pmax_tools(mcp, mcp.zyppia_writer, audiences)

    # ---------------------------------------------------------------- phase 5: Analytics, Search Console, Merchant, site tags

    apis = GoogleApis(ads)
    mcp.zyppia_writer.apis = apis
    ga = register_analytics_tools(mcp, mcp.zyppia_writer, apis)
    sc = register_search_console_tools(mcp, mcp.zyppia_writer, apis)
    register_merchant_tools(mcp, mcp.zyppia_writer, apis)
    register_site_tag_tools(mcp, mcp.zyppia_writer)

    # ---------------------------------------------------------------- analyst: positions, GA4 funnel, combined report
    gi = register_ga4_insight_tools(mcp, mcp.zyppia_writer, ga)
    register_analyst_tools(mcp, mcp.zyppia_writer, gi, sc)

    # ---------------------------------------------------------------- phase 3: audits and planning

    @mcp.tool(annotations=READ_ONLY)
    async def account_health_check(
        customer_id: Annotated[str, Field(description="Client account ID, e.g. 399-355-6480")],
        days: Annotated[int, Field(ge=7, le=90, description="How many days of data to check.")] = 30,
    ) -> dict[str, Any]:
        """Audit one account: conversion tracking, budget-limited campaigns, search terms that cost money
        without converting, low Quality Score keywords, disapproved or weak ads, ad groups with no ads,
        missing sitelinks/callouts/calls and risky settings. Returns a 0-100 score and issues ranked by
        severity, each with the change tool and arguments that would fix it (as a preview)."""
        return await run("account_health_check", customer_id,
                         lambda user, grt: HealthCheck(ads, grt, ads.account(user, grt, customer_id), days).run())

    @mcp.tool(annotations=READ_ONLY)
    async def website_to_campaign_plan(
        customer_id: Annotated[str, Field(description="The client account the campaign is for.")],
        url: Annotated[str, Field(description="The client's website or landing page, https://...")],
        location_ids: Annotated[list[str] | None, Field(description="Location IDs from find_locations.")] = None,
        language_id: str = "1000",
        max_ideas: Annotated[int, Field(ge=10, le=500)] = 150,
    ) -> dict[str, Any]:
        """Read a client's website and gather what's needed to plan a Search campaign: page title, headings,
        text, phone numbers, other pages, and Keyword Planner ideas for the site (when Basic API access is on).
        Use the result to draft ad groups by theme, keywords, ad text, sitelinks and callouts; show the plan to the
        person, then build it with create_search_campaign (created paused) and the other change tools."""

        def go(user, grt):
            acct = ads.account(user, grt, customer_id)
            page = research.fetch_page(url)
            out: dict[str, Any] = {"account": acct.name, "currency": acct.currency, "website": page}
            try:
                out["keyword_ideas"] = research.keyword_ideas(ads, grt, acct, None, page["url"], location_ids,
                                                              language_id, False, max_ideas)
            except AdsError as e:
                out["keyword_ideas"] = []
                out["keyword_ideas_note"] = str(e) + " Until then, suggest keywords from the website text instead."
            out["next_step"] = (
                "Draft a plan: 2-6 ad groups by service/theme, 5-20 keywords each (phrase and exact), one responsive "
                "search ad per group using words from the site (headlines max 30 chars, descriptions max 90), "
                "4 sitelinks from pages_on_site, 4 callouts, and a daily budget. Show it to the person before creating."
            )
            return out

        return await run("website_to_campaign_plan", customer_id, go)

    return _finish(mcp, provider, ads)


# Tools from register_write_tools that the GMB connector shares with Ads: everything else there is Google Ads only.
GMB_SHARED_WRITE_TOOLS = ("apply_change", "apply_changes", "undo_change")


def _register_gmb_tools(mcp: FastMCP, settings: Settings, ads: AdsGateway, provider, run) -> None:
    """Business Profile and rank tracking tools, plus apply/undo. No Google Ads tools."""
    sink = FastMCP("ads-tools-not-exposed")
    w = register_write_tools(sink, settings, ads, provider.sealer, run)
    for name in GMB_SHARED_WRITE_TOOLS:
        t = sink._tool_manager.get_tool(name)
        mcp.add_tool(t.fn, name=t.name, description=t.description, annotations=t.annotations)
    mcp.zyppia_writer = w
    apis = GoogleApis(ads)
    w.apis = apis
    gbp = register_gbp_tools(mcp, w, apis)
    register_rank_tools(mcp, w, settings, gbp)


# GA4 read tools the SEO connector shares with Ads (the rest of the GA4 tools change setup, which SEO never does).
SEO_SHARED_GA4_TOOLS = ("ga4_list_properties", "ga4_report")


# The SEO connector's only changes are WordPress ones; it shares apply and undo with the other connectors.
SEO_SHARED_WRITE_TOOLS = ("apply_change", "undo_change")


def _register_seo_tools(mcp: FastMCP, settings: Settings, ads: AdsGateway, provider, run) -> None:
    """Search Console, GA4 reports, on-page audits, content planning, and WordPress changes (preview -> apply -> undo)."""
    sink = FastMCP("tools-not-exposed")
    w = register_write_tools(sink, settings, ads, provider.sealer, run)
    for name in SEO_SHARED_WRITE_TOOLS:
        t = sink._tool_manager.get_tool(name)
        mcp.add_tool(t.fn, name=t.name, description=t.description, annotations=t.annotations)
    mcp.zyppia_writer = w
    apis = GoogleApis(ads)
    w.apis = apis
    sc = register_search_console_tools(mcp, w, apis)
    sc.seo = True
    ga = register_analytics_tools(sink, w, apis)
    for name in SEO_SHARED_GA4_TOOLS:
        t = sink._tool_manager.get_tool(name)
        mcp.add_tool(t.fn, name=t.name, description=t.description, annotations=t.annotations)
    seo = register_seo_tools(mcp, w, settings, sc, ga)
    register_content_tools(mcp, w, seo)
    register_keyword_tools(mcp, w, seo)
    register_wordpress_tools(mcp, w, settings)
    register_link_tools(mcp, w, settings)
    register_ai_tools(mcp, w, settings, seo)


def _finish(mcp: FastMCP, provider, ads: AdsGateway) -> FastMCP:
    @mcp.custom_route("/oauth/google/callback", methods=["GET"])
    async def google_callback(request: Request):
        return await provider.google_callback(request)

    # Cloud Run's front end reserves paths ending in "z" (it answers /healthz with its own 404 on run.app
    # addresses), so the scripts check /health. /healthz stays for anything already using it.
    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request):
        return JSONResponse({"ok": True})

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(request: Request):
        return JSONResponse({"ok": True})

    mcp.zyppia_provider = provider  # exposed for tests
    mcp.zyppia_ads = ads
    return mcp


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = load_settings()
    server = build_server(settings)
    import uvicorn

    uvicorn.run(server.streamable_http_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
