"""Zyppia SEO: exact-phrase keyword gaps, and the SEO playbook the connector works from.

keyword_gaps finds searches Google already shows a page for (Search Console) whose exact words are not on that
page, and says where to add each one. The classic case: a category page ranks #7 for "canvas tote bag pakistan"
without ever using the phrase; putting it, word for word and naturally, in the title, a heading or the copy is
often the cheapest way to move up, because Google already thinks the page is relevant.
"""

from __future__ import annotations

import re
from typing import Annotated, Any
from urllib.parse import urlparse

from pydantic import Field

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import seo_crawl
from .ads import AdsError
from .seo import Seo, expected_ctr, period
from .seo_content import QUESTION
from .writes import Writer

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
MAX_PAGES = 15


def norm_text(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", (text or "").lower())) + " "


def _stem(w: str) -> str:
    return w[:-2] if w.endswith("es") and len(w) > 4 else w[:-1] if w.endswith("s") and len(w) > 3 else w


def match(phrase: str, text: str) -> str:
    """How a search phrase appears in a text: 'exact', 'variant' (plurals or a few words between, same order),
    'scattered' (every word somewhere) or 'missing'."""
    q = norm_text(phrase).split()
    t = norm_text(text)
    if not q:
        return "missing"
    if f" {' '.join(q)} " in t:
        return "exact"
    tw = t.split()
    qs = [_stem(w) for w in q]
    ts = [_stem(w) for w in tw]
    if f" {' '.join(qs)} " in f" {' '.join(ts)} ":
        return "variant"
    for i, w in enumerate(ts):  # same order within a short window
        if w != qs[0]:
            continue
        j, k = i, 1
        while k < len(qs) and j < i + len(qs) + 3:
            j += 1
            if j < len(ts) and ts[j] == qs[k]:
                k += 1
        if k == len(qs):
            return "variant"
    present = set(ts)
    return "scattered" if all(w in present for w in qs) else "missing"


def visible_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript|template|svg)\b.*?</\1>", " ", html)
    return re.sub(r"<[^>]+>", " ", html)


def placements(p: dict[str, Any], body: str, url: str) -> dict[str, str]:
    first = " ".join(" ".join(p["paragraphs"]).split()[:100])
    return {
        "title": p["title"], "meta_description": p["description"], "h1": " | ".join(p["h1"]),
        "headings": " | ".join(t for h, t in p["headings"] if h != "h1"), "first_100_words": first,
        "page_text": body, "image_alt": " | ".join(p.get("image_alts") or []),
        "url": urlparse(url).path.replace("-", " ").replace("/", " "),
    }


def advise(row: dict[str, Any], where: dict[str, str], rank: int, page_title_has_top: bool) -> list[str]:
    """Where to put the exact phrase, most valuable first. One or two natural uses, never stuffing."""
    q = row["query"]
    tips = []
    if rank == 0 and where["title"] != "exact":
        tips.append(f"Title: lead with '{q}' (keep it under 60 characters and readable).")
    elif rank <= 2 and where["title"] != "exact" and not page_title_has_top:
        tips.append(f"Title or H1: work '{q}' in if it fits the page's main topic.")
    if QUESTION.search(q):
        tips.append(f"FAQ: add '{q[0].upper() + q[1:].rstrip('?')}?' as a question heading with a 40-60 word direct answer.")
    elif where["headings"] != "exact" and rank <= 4:
        tips.append(f"Heading: an H2 using '{q}' word for word, with a short paragraph under it.")
    if where["page_text"] != "exact":
        tips.append(f"Copy: one natural sentence with '{q}' exactly as searched, ideally in the first 100 words.")
    if where["image_alt"] != "exact" and rank <= 3:
        tips.append("Image alt: describe a product photo using the phrase, if it truly describes the image.")
    if where["meta_description"] != "exact" and rank <= 1:
        tips.append("Meta description: include the phrase (Google bolds it in results, which lifts clicks).")
    return tips


class KeywordGaps:
    def __init__(self, seo: Seo, fetch=None):
        self.seo = seo
        self.fetch = fetch or seo_crawl.safe_fetch

    def brand_words(self, site: str, brands: list[str]) -> set[str]:
        host = site.removeprefix("sc-domain:").split("://")[-1].split("/")[0].removeprefix("www.")
        out = {host.split(".")[0].lower()}
        for b in brands:
            out |= set(norm_text(b).split())
        return {w for w in out if len(w) >= 3}

    def page_gaps(self, url: str, rows: list[dict[str, Any]], brand: set[str], max_position: float,
                  min_impressions: int, show_covered: bool) -> dict[str, Any]:
        f = self.fetch(url)
        if f["status"] != 200 or not f["body"]:
            return {"page": url, "error": f"didn't open ({f['status'] or f.get('error')})"}
        p = seo_crawl.parse(f["body"], f["final_url"])
        where_text = placements(p, visible_text(f["body"]), f["final_url"])
        rows = sorted((r for r in rows if r["impressions"] >= min_impressions and r["position"] <= max_position
                       and not (set(norm_text(r["query"]).split()) & brand)),
                      key=lambda r: (-r["impressions"], r["position"]))
        top_in_title = bool(rows) and match(rows[0]["query"], p["title"]) == "exact"
        gaps, covered = [], []
        for i, r in enumerate(rows):
            where = {k: match(r["query"], v) for k, v in where_text.items()}
            target = 1 if r["position"] <= 3 else 3
            gain = max(0, round(r["impressions"] * (expected_ctr(target) - r["ctr"])))
            item = {"query": r["query"], "impressions": r["impressions"], "clicks": r["clicks"],
                    "position": r["position"], "on_page": where["page_text"],
                    "found_in": [k for k, v in where.items() if v == "exact"],
                    f"estimated_extra_clicks_at_position_{target}": gain}
            if where["page_text"] == "exact" and where["title"] == "exact":
                covered.append(item)
                continue
            if where["page_text"] == "exact":
                item["note"] = "On the page, but not in the title or headings: give it a more prominent spot."
            item["add_it_to"] = advise(r, where, i, top_in_title)
            item["_score"] = r["impressions"] * (1.5 if 4 <= r["position"] <= 15 else 1) * (
                2 if where["page_text"] in ("missing", "scattered") else 1)
            gaps.append(item)
        gaps.sort(key=lambda x: -x["_score"])
        for g in gaps:
            g.pop("_score")
        out = {"page": seo_crawl.norm(f["final_url"]), "title": p["title"], "h1": p["h1"], "words": p["words"],
               "searches_checked": len(rows), "exact_phrase_gaps": gaps}
        if show_covered:
            out["already_covered"] = covered
        return out

    def gaps(self, grt: str, ref: str, page: str | None, days: int, min_impressions: int, max_position: float,
             max_pages: int, brand_names: list[str], show_covered: bool) -> dict[str, Any]:
        site = self.seo.sc.site(grt, ref)
        start, end = period(days, None, None)
        brand = self.brand_words(site, brand_names)
        if page:
            rows = self.seo._rows(grt, site, start, end, ["query"],
                                  [{"dimension": "page", "operator": "equals", "expression": page}], limit=1000)
            if not rows and page.endswith("/"):
                rows = self.seo._rows(grt, site, start, end, ["query"],
                                      [{"dimension": "page", "operator": "equals", "expression": page.rstrip("/")}],
                                      limit=1000)
            if not rows:
                raise AdsError(f"Search Console has no searches for {page} in the last {days} days. Check the exact "
                               "address (https, www, trailing slash) or try a longer period.")
            results = [self.page_gaps(page, rows, brand, max_position, min_impressions, show_covered)]
        else:
            by_page: dict[str, list[dict[str, Any]]] = {}
            for r in self.seo._rows(grt, site, start, end, ["query", "page"]):
                by_page.setdefault(r["page"], []).append(r)
            ranked = sorted(by_page.items(), key=lambda kv: -sum(
                r["impressions"] for r in kv[1] if 3 < r["position"] <= max_position))
            results = [self.page_gaps(u, rows, brand, max_position, min_impressions, show_covered)
                       for u, rows in ranked[:max_pages]]
            results = [r for r in results if r.get("exact_phrase_gaps") or r.get("error")]
        return {
            "site": site, "period": f"{start} to {end}", "pages": results,
            "how_to_use": (
                "Each search is one Google already shows the page for, but whose exact words aren't used (or only in "
                "the copy, not the title/headings). Add the biggest ones word for word, once or twice, where "
                "add_it_to says: title and H1 for the main one, an H2 or FAQ for the next few, a natural sentence "
                "for the rest. Group near-duplicates (singular/plural, city names) into one heading or sentence. "
                "Never stuff: the page must still read well. Then re-check positions in 2-4 weeks."),
            "apply": ("On connected WordPress posts, pages, products and category/tag pages (WooCommerce product "
                      "categories too): wp_update_seo (title, description, focus keyword) and wp_edit_content (headings "
                      "and copy; on a category page it edits the category description), each previewed first."),
            "note": "Brand searches are left out. Extra clicks are estimates from typical click rates by position.",
        }


# --------------------------------------------------------------------- playbook

PLAYBOOK: dict[str, dict[str, Any]] = {
    "exact_phrase_gaps": {
        "when": "A page ranks 4-20 for a search whose exact words aren't on the page.",
        "do": ["Use the search word for word in the title (main one), an H2 or FAQ question, and one natural "
               "sentence in the first 100 words.", "Cover close variants (plural, city) in the same section.",
               "Re-check positions after 2-4 weeks; keep what moved."],
        "tool": "keyword_gaps",
    },
    "striking_distance": {
        "when": "Searches at positions 4-20 with real impressions.",
        "do": ["Improve the ranking page before writing anything new.", "Add a section that fully answers the search.",
               "Add 2-3 internal links to the page with that search as anchor text."],
        "tool": "gsc_striking_distance",
    },
    "low_ctr_titles": {
        "when": "Position 1-5 but clicks well below normal for that position.",
        "do": ["Rewrite the title: search first, a concrete benefit or number (price, delivery, year), brand last.",
               "Rewrite the meta description as a pitch with the search in it.", "Check again after 2 weeks."],
        "tool": "seo_action_plan",
    },
    "cannibalisation": {
        "when": "Two of the site's pages swap positions for the same search.",
        "do": ["Pick one page to keep; point the other's internal links to it.",
               "Merge the weaker content in and 301-redirect it, or retarget it to a different search."],
        "tool": "gsc_cannibalisation",
    },
    "internal_links": {
        "when": "A page that matters has few links from the site's other pages.",
        "do": ["Link from related, well-visited pages using descriptive anchors that match searches.",
               "Put links in body copy, not only menus and footers."],
        "tool": "internal_link_suggestions",
    },
    "content_decay": {
        "when": "A page is losing clicks over 3-6 months.",
        "do": ["Update facts, prices, dates and examples; add what newer top results cover.",
               "Change the 'last updated' date only when content really changed."],
        "tool": "gsc_trends",
    },
    "category_pages": {
        "when": "E-commerce category pages (shop, bags, shoes).",
        "do": ["Write a short intro above the products using the main search, and a longer FAQ-style section below.",
               "Use the category's searches in product names and image alt text where true.",
               "Link to sub-categories and buying guides.",
               "On WordPress, wp_edit_content edits the category description and wp_update_seo its title and meta."],
        "tool": "keyword_gaps",
    },
    "ai_answers": {
        "when": "To be quoted in AI Overviews, ChatGPT, Perplexity and Copilot.",
        "do": ["Open each section with a 1-2 sentence direct answer.", "Use question headings with short answers.",
               "Show who wrote it and when; add schema (FAQ, Product, Organization with sameAs).",
               "Allow OAI-SearchBot, PerplexityBot and Googlebot in robots.txt."],
        "tool": "ai_readiness_audit, then ai_visibility_check to see who AI engines cite",
    },
    "links": {
        "when": "Pages need authority to move from page 2 to page 1.",
        "do": ["Unlinked mentions first, then broken links and resource pages, then guest posts.",
               "Never buy links or join link schemes."],
        "tool": "link_prospects",
    },
    "never": {
        "when": "Always.",
        "do": ["No keyword stuffing, hidden text, doorway pages or mass AI pages without real value.",
               "No fake reviews or paid links. Google's spam updates target exactly these."],
        "tool": None,
    },
}


def register_keyword_tools(mcp: FastMCP, w: Writer, seo: Seo) -> KeywordGaps:
    kg = KeywordGaps(seo)

    @mcp.tool(annotations=READ_ONLY)
    async def keyword_gaps(
        site: Annotated[str, Field(description="The website, e.g. zwore.pk or sc-domain:zwore.pk.")],
        page: Annotated[str | None, Field(description="One page, exactly as in Search Console. Empty = the pages with the most to gain.")] = None,
        days: Annotated[int, Field(ge=7, le=480)] = 90,
        min_impressions: Annotated[int, Field(ge=1)] = 1,
        max_position: Annotated[float, Field(ge=1, le=100)] = 30,
        max_pages: Annotated[int, Field(ge=1, le=MAX_PAGES)] = 8,
        brand_names: Annotated[list[str] | None, Field(description="Brand words to leave out (the domain name is always left out).")] = None,
        show_covered: bool = False,
    ) -> dict[str, Any]:
        """Exact-phrase keyword gaps: searches Google already shows a page for (Search Console) whose exact words
        are missing from the page, or only in the copy and not the title or headings, ranked by impressions and
        position. For each: where the phrase is now (title, meta description, H1, headings, first 100 words, copy,
        image alt, address) and where to add it word for word. For one page, or the pages with the most to gain."""
        return await w.run("keyword_gaps", None, lambda user, grt: kg.gaps(
            grt, site, page, days, min_impressions, max_position, max_pages, brand_names or [], show_covered))

    @mcp.tool(annotations=READ_ONLY)
    async def seo_playbook(
        topic: Annotated[str | None, Field(description="One of the playbook topics, or empty for all.")] = None,
    ) -> dict[str, Any]:
        """The SEO techniques this connector works from: when each applies, what to do, and which tool finds it
        (exact-phrase gaps, striking distance, low-CTR titles, cannibalisation, internal links, decay, category
        pages, AI answers, links, and what never to do)."""
        if topic and topic in PLAYBOOK:
            return {topic: PLAYBOOK[topic]}
        return {"playbook": PLAYBOOK, "order_of_work": [
            "Fix what stops pages being indexed.", "Exact-phrase gaps and striking distance on pages that already rank.",
            "Low-CTR titles.", "Cannibalisation and internal links.", "Refresh decaying pages.",
            "New content for real gaps.", "Links, starting with unlinked mentions."]}

    return kg
