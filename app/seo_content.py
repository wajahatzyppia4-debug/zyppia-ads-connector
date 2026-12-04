"""Zyppia SEO, phase 2 (read only): internal link suggestions, content gaps, content briefs and an AI search
readiness audit. Works for any CMS; on connected WordPress sites the results point to the wp_* tools that apply them.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import Field

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .ads import AdsError
from . import seo_crawl
from .search_console import _host, period
from .seo import Seo, expected_ctr
from .writes import Writer

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
STOP = set("a an and are as at be best by can do does for from get how i in is it my near of on or the to vs what "
           "when where which who why with you your me cost price prices".split())
QUESTION = re.compile(r"^(how|what|why|when|where|which|who|can|does|do|is|are|should|will)\b|\?$", re.I)


def words(q: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", q.lower()) if w not in STOP and len(w) > 1}


def intent(queries: list[str]) -> str:
    text = " ".join(queries).lower()
    if any(QUESTION.search(q) for q in queries):
        kind = "guide or blog post answering the questions"
    elif re.search(r"\b(vs|versus|best|top|compare|review)\b", text):
        kind = "comparison or 'best of' post"
    elif re.search(r"\b(price|prices|cost|rates|cheap|package)\b", text):
        kind = "service page with clear prices (or a pricing section)"
    elif re.search(r"\b(near me|in [a-z]+)\b", text):
        kind = "service or location page"
    else:
        kind = "service page or in-depth guide"
    return kind


def cluster(rows: list[dict[str, Any]], threshold: float = 0.5) -> list[list[dict[str, Any]]]:
    """Greedy grouping of searches that share most of their meaningful words (biggest first)."""
    groups: list[tuple[set[str], list[dict[str, Any]]]] = []
    for r in sorted(rows, key=lambda r: -r["impressions"]):
        ws = words(r["query"])
        if not ws:
            continue
        for seed, items in groups:
            if len(ws & seed) / len(ws | seed) >= threshold or ws <= seed or seed <= ws:
                items.append(r)
                break
        else:
            groups.append((ws, [r]))
    return [items for _, items in groups]


class SeoContent:
    def __init__(self, seo: Seo, wp_hosts):
        self.seo, self.sc = seo, seo.sc
        self.wp_hosts = wp_hosts  # callable -> set of connected WordPress hosts

    def _home(self, site: str) -> str:
        s = site.removeprefix("sc-domain:")
        return s if s.startswith("http") else "https://" + s

    def _page_queries(self, grt, site, page, days=90, limit=10):
        start, end = period(days, None, None)
        rows = self.sc.query(grt, site, start, end, ["query"],
                             [{"dimension": "page", "operator": "equals", "expression": page}], "web", 200)
        return sorted(rows, key=lambda r: -r["impressions"])[:limit]

    # ------------------------------------------------------------- internal links

    def link_suggestions(self, grt: str, ref: str, target_url: str | None, crawl_pages: int,
                         max_targets: int) -> dict[str, Any]:
        site = self.sc.site(grt, ref)
        crawl = seo_crawl.crawl(self._home(site), crawl_pages, keep_pages=True)
        pages: dict[str, dict[str, Any]] = crawl.pop("_pages")
        inlinks = crawl.pop("_inlinks")
        if target_url:
            targets = [seo_crawl.norm(target_url)]
        else:
            sd = self.seo.striking_distance(grt, site, 28, 30, 4, 20, None, 200)["rows"]
            targets = list(dict.fromkeys(seo_crawl.norm(r["page"]) for r in sd))
            weak = [u for u, p in pages.items() if p.get("status") == 200 and "title" in p and not p.get("noindex")
                    and len(inlinks.get(u, set()) - {u}) <= 1]
            targets = list(dict.fromkeys(targets + weak))
        targets = targets[:max_targets]
        wp_hosts = self.wp_hosts()
        out = []
        for t in targets:
            gsc_url = t if t in pages else t
            queries = [q for q in self._page_queries(grt, site, gsc_url) if 1 <= len(q["query"].split()) <= 6]
            if not queries and t.rstrip("/") != t:
                queries = self._page_queries(grt, site, t.rstrip("/"))
            phrases = [(q["query"], q["impressions"]) for q in queries]
            tp = pages.get(t) or {}
            if tp.get("h1"):
                phrases.append((tp["h1"][0], 0))
            sugg: list[dict[str, Any]] = []
            for src, p in pages.items():
                if src == t or p.get("status") != 200 or not p.get("paragraphs") or p.get("noindex"):
                    continue
                if any(l["url"].rstrip("/") == t.rstrip("/") for l in p.get("internal_links") or []):
                    continue
                for phrase, imp in phrases:
                    pat = re.compile(r"(?<![\w-])" + re.escape(phrase) + r"(?![\w-])", re.I)
                    hit = next((para for para in p["paragraphs"] if pat.search(para)), None)
                    if hit:
                        m = pat.search(hit)
                        sugg.append({"from_page": src, "anchor_text": m.group(0), "target_url": t,
                                     "sentence": hit[max(0, m.start() - 90):m.end() + 90],
                                     "search_impressions": imp,
                                     **({"apply_with": "wp_add_internal_links"} if _host(src) in wp_hosts else {})})
                        break
            sugg.sort(key=lambda s: -s["search_impressions"])
            out.append({"target": t, "links_in_now": len(inlinks.get(t, set()) - {t}),
                        "searches_it_shows_for": [q["query"] for q in queries[:5]], "suggestions": sugg[:6]})
        return {"site": site, "pages_crawled": crawl["pages_crawled"], "targets": out,
                "how_to_use": ("Each suggestion is a sentence that already contains words people search for; turning "
                               "those words into a link tells Google what the target page is about. On connected "
                               "WordPress sites apply them with wp_add_internal_links (preview first); elsewhere "
                               "hand the list to whoever edits the site.")}

    # ------------------------------------------------------------- content gaps

    def gaps(self, grt: str, ref: str, days: int, min_impressions: int, max_ideas: int) -> dict[str, Any]:
        site = self.sc.site(grt, ref)
        start, end = period(days, None, None)
        rows = self.sc.query(grt, site, start, end, ["query", "page"], [], "web", 25000)
        by_q: dict[str, dict[str, Any]] = {}
        for r in rows:
            q = by_q.setdefault(r["query"], {"query": r["query"], "impressions": 0, "clicks": 0, "best_position": 999,
                                             "best_page": None})
            q["impressions"] += r["impressions"]
            q["clicks"] += r["clicks"]
            if r["position"] < q["best_position"]:
                q["best_position"], q["best_page"] = r["position"], r["page"]
        weak = [q for q in by_q.values() if q["impressions"] >= min_impressions and q["best_position"] > 10]
        ideas = []
        for g in cluster(weak):
            imp = sum(q["impressions"] for q in g)
            best = min(g, key=lambda q: q["best_position"])
            page = best["best_page"]
            generic = seo_crawl.norm(page or "").rstrip("/").count("/") <= 2  # home page or a top-level page
            new = best["best_position"] > 20 or generic
            qs = [q["query"] for q in g]
            ideas.append({
                "topic": g[0]["query"], "impressions": imp,
                "estimated_clicks_if_top_3": round(imp * expected_ctr(3)),
                "best_position_now": best["best_position"], "page_google_uses_now": page,
                "do": ("create a new " + intent(qs)) if new else f"expand {page} to cover these searches fully",
                "questions": [q for q in qs if QUESTION.search(q)][:8],
                "searches": qs[:10],
            })
        ideas.sort(key=lambda i: -i["impressions"])
        return {"site": site, "period": f"{start} to {end}", "count": len(ideas), "ideas": ideas[:max_ideas],
                "how_to_use": ("Google already shows the site for these searches but no page answers them well "
                               "(position 11+). Biggest topics first; run content_brief on one to plan the page."),
                "not_covered": ("Topics the site gets no impressions for at all (what competitors rank for) aren't in "
                                "Search Console: use the Ahrefs connector's organic keywords / competitor gap for those.")}

    # ------------------------------------------------------------- content brief

    def brief(self, grt: str, ref: str, topic: str, days: int) -> dict[str, Any]:
        site = self.sc.site(grt, ref)
        tw = words(topic)
        if not tw:
            raise AdsError("Give a topic with at least one meaningful word, e.g. 'desert safari prices'.")
        start, end = period(days, None, None)
        main = max(tw, key=len)
        rows = self.sc.query(grt, site, start, end, ["query", "page"],
                             [{"dimension": "query", "operator": "contains", "expression": main}], "web", 25000)
        related = [r for r in rows if len(words(r["query"]) & tw) >= max(1, min(len(tw), 2))]
        by_q: dict[str, dict[str, Any]] = {}
        by_page: dict[str, dict[str, Any]] = {}
        for r in related:
            q = by_q.setdefault(r["query"], {"query": r["query"], "impressions": 0, "position": r["position"]})
            q["impressions"] += r["impressions"]
            q["position"] = min(q["position"], r["position"])
            p = by_page.setdefault(r["page"], {"page": r["page"], "impressions": 0, "clicks": 0, "searches": 0,
                                               "_pos": 0.0})
            p["impressions"] += r["impressions"]
            p["clicks"] += r["clicks"]
            p["searches"] += 1
            p["_pos"] += r["position"] * r["impressions"]
        for p in by_page.values():
            p["avg_position"] = round(p.pop("_pos") / max(1, p["impressions"]), 1)
        queries = sorted(by_q.values(), key=lambda q: -q["impressions"])
        pages = sorted(by_page.values(), key=lambda p: -p["impressions"])
        questions = [q["query"] for q in queries if QUESTION.search(q["query"])]
        existing = next((p for p in pages if p["avg_position"] <= 20), None)
        terms: dict[str, int] = {}
        for q in queries:
            for wd in words(q["query"]) - tw:
                terms[wd] = terms.get(wd, 0) + q["impressions"]
        outline = [f"H1: {topic.strip().capitalize()}",
                   "Opening: 2-3 sentences that answer the main question directly (what, how much, where, how long)"]
        seen: set[frozenset[str]] = set()
        for qn in questions:
            key = frozenset(words(qn))
            if key in seen:
                continue
            seen.add(key)
            outline.append(f"H2: {qn.rstrip('?').capitalize()}?")
            if len(outline) >= 10:
                break
        outline += ["H2: Prices / options (a table if there are several)", "H2: FAQs (the questions above, short answers)",
                    "Call to action with contact or booking"]
        return {
            "site": site, "topic": topic, "period": f"{start} to {end}",
            "recommendation": (f"Improve the existing page {existing['page']} (it already ranks around position "
                               f"{existing['avg_position']}); a new page would compete with it."
                               if existing else "Create a new page: no page on the site ranks in the top 20 for this."),
            "searches_to_cover": queries[:30],
            "questions_people_ask": questions[:15],
            "terms_to_use": [t for t, _ in sorted(terms.items(), key=lambda kv: -kv[1])[:20]],
            "pages_on_site_for_this_topic": pages[:8],
            "suggested_outline": outline,
            "writing_guidelines": [
                "Answer first: the opening gives the direct answer; AI Overviews and ChatGPT quote pages that do.",
                "Cover every search in searches_to_cover naturally, using its words in headings where it fits.",
                "Be specific: real prices, times, steps, places, examples and photos from the business; no filler.",
                "Show who wrote it and when (author and date), and link to 2-4 related pages on the site.",
                "Add FAQPage schema only for FAQs that appear on the page (wp_set_schema).",
            ],
            "next_step": ("Write the draft from this brief and show it to the person. On a connected WordPress site, "
                          "save it with wp_create_draft (or wp_edit_content to improve the existing page)."),
            "note": ("Built from the site's own Search Console data. For search volumes and what competitors rank for, "
                     "add the Ahrefs connector's keyword data."),
        }

    # ------------------------------------------------------------- AI search readiness

    def ai_readiness(self, url: str, max_pages: int) -> dict[str, Any]:
        crawl = seo_crawl.crawl(url, max_pages, keep_pages=True)
        pages = crawl.pop("_pages")
        crawl.pop("_inlinks")
        robots = crawl["robots"]
        home = crawl["site"]
        hp = pages.get(home) or next(iter(pages.values()), {})
        ok = [p for p in pages.values() if p.get("status") == 200 and "title" in p and not p.get("noindex")]
        n = max(1, len(ok))

        def share(pred) -> float:
            return round(sum(1 for p in ok if pred(p)) / n, 2)

        checks: list[dict[str, Any]] = []

        def check(name, passed, weight, fix, detail=None):
            checks.append({"check": name, "ok": bool(passed), "weight": weight,
                           **({"detail": detail} if detail is not None else {}), **({} if passed else {"fix": fix})})

        acc = robots["crawler_access"]
        for bot, w in (("Googlebot", 20), ("Bingbot", 10), ("OAI-SearchBot", 10), ("PerplexityBot", 5),
                       ("ChatGPT-User", 5)):
            check(f"robots.txt lets {bot} in ({acc[bot]['used_for']})", acc[bot]["allowed"], w,
                  f"Allow {bot} in robots.txt unless there's a reason not to.")
        answer_first = share(lambda p: p["paragraphs"] and 15 <= len(p["paragraphs"][0].split()) <= 60)
        check("Pages open with a direct answer", answer_first >= 0.5, 10,
              "Start key pages with a 1-3 sentence answer to the page's main question.", f"{int(answer_first * 100)}% of pages")
        faq = share(lambda p: any(t.strip().endswith("?") for _, t in p["headings"]) or "FAQPage" in p["schema"])
        check("Pages answer real questions (question headings or FAQs)", faq >= 0.3, 8,
              "Add FAQ sections using the questions from Search Console (content_brief lists them).",
              f"{int(faq * 100)}% of pages")
        org = {"Organization", "LocalBusiness", "Corporation"} & set(hp.get("schema") or []) or any(
            t.endswith("Business") or t in ("TravelAgency", "Store", "Restaurant", "ProfessionalService")
            for t in hp.get("schema") or [])
        check("Home page says who the business is (Organization / LocalBusiness schema)", org, 8,
              "Add Organization or LocalBusiness JSON-LD on the home page with name, logo, address, phone and sameAs.")
        check("Brand profiles linked (schema sameAs)", hp.get("same_as"), 4,
              "List the business's Google Business Profile, Facebook, LinkedIn, etc. in sameAs: AI tools use these to "
              "confirm the brand.")
        dated = share(lambda p: p.get("published") or p.get("modified"))
        check("Pages show when they were written or updated", dated >= 0.5, 5,
              "Show and mark up publish/updated dates (Article schema datePublished/dateModified).", f"{int(dated * 100)}%")
        authored = share(lambda p: p.get("author"))
        check("Pages show who wrote them", authored >= 0.3, 4, "Add author names with a short bio on articles.",
              f"{int(authored * 100)}%")
        js = share(lambda p: p.get("html_bytes", 0) > 50000 and p["words"] < 150)
        check("Content is in the HTML (not only built by JavaScript)", js <= 0.2, 8,
              "Most AI crawlers don't run JavaScript: make sure the main text is in the page's HTML (server-side render).",
              f"{int(js * 100)}% of pages look JavaScript-only")
        deep = share(lambda p: p["words"] >= 500)
        check("Pages have enough depth to be cited", deep >= 0.4, 6,
              "Expand key pages with specifics (numbers, steps, comparisons) that an AI answer can quote.",
              f"{int(deep * 100)}% have 500+ words")
        check("Sitemap found", crawl["sitemap"].get("urls_found"), 5, "Publish a sitemap and list it in robots.txt.")
        check("Verified in Bing Webmaster Tools (feeds Copilot and ChatGPT search)", hp.get("bing_verified"), 5,
              "Verify the site in Bing Webmaster Tools (import from Search Console in one click) and submit the "
              "sitemap; its AI Performance report shows Copilot citations.")
        check("llms.txt file (optional, low impact today)", robots["llms_txt"], 2,
              "Optional: add /llms.txt listing the key pages. Few AI tools use it yet, so do this last.")
        total = sum(c["weight"] for c in checks)
        score = round(100 * sum(c["weight"] for c in checks if c["ok"]) / total)
        fixes = sorted([c for c in checks if not c["ok"]], key=lambda c: -c["weight"])
        for c in checks:
            c.pop("weight")
        training = {b: acc[b]["allowed"] for b in ("GPTBot", "Google-Extended", "ClaudeBot")}
        return {
            "site": home, "pages_checked": len(ok), "score": score,
            "fix_first": [{"check": c["check"], "fix": c["fix"], **({"detail": c["detail"]} if "detail" in c else {})}
                          for c in fixes],
            "passed": [c["check"] for c in checks if c["ok"]],
            "ai_training_bots": {"allowed": training, "note": (
                "These bots collect training data. Blocking them doesn't remove the site from ChatGPT search, AI "
                "Overviews or Perplexity answers; it's a business choice.")},
            "measure_results_with": [
                "ga4_ai_referrals: visits from ChatGPT, Perplexity, Gemini, Copilot",
                "Search Console's Generative AI report (AI Overviews / AI Mode impressions and clicks; in the Search "
                "Console website, not yet in its API)",
                "Bing Webmaster Tools > AI Performance: Copilot citations and citation share",
                "Ahrefs Brand Radar: how often AI answers mention the brand vs competitors",
            ],
            "honesty": ("This checks what the site controls. Whether an AI answer cites the site also depends on its "
                        "authority, reviews and mentions elsewhere, which no tool can guarantee."),
        }


Site = Annotated[str, Field(description="The website, e.g. example.com or sc-domain:example.com.")]


def register_content_tools(mcp: FastMCP, w: Writer, seo: Seo) -> SeoContent:
    sc = SeoContent(seo, lambda: set((w.wp.sites if w.wp else {}).keys()))

    @mcp.tool(annotations=READ_ONLY)
    async def internal_link_suggestions(
        site: Site,
        target_url: Annotated[str | None, Field(description="One page to find links for. Empty = the pages that need them most.")] = None,
        crawl_pages: Annotated[int, Field(ge=10, le=200)] = 60,
        max_targets: Annotated[int, Field(ge=1, le=20)] = 5,
    ) -> dict[str, Any]:
        """Internal links to add: for pages that nearly rank (or have few links in), sentences on other pages that
        already use the words people search for, ready to become links. Any CMS; on connected WordPress sites
        apply them with wp_add_internal_links."""
        return await w.run("internal_link_suggestions", None, lambda user, grt: sc.link_suggestions(
            grt, site, target_url, crawl_pages, max_targets))

    @mcp.tool(annotations=READ_ONLY)
    async def content_gaps(
        site: Site,
        days: Annotated[int, Field(ge=28, le=480)] = 90,
        min_impressions: Annotated[int, Field(ge=5)] = 30,
        max_ideas: Annotated[int, Field(ge=5, le=100)] = 25,
    ) -> dict[str, Any]:
        """Content to add: groups of searches Google shows the site for where no page answers well (position 11+),
        biggest first, each with whether to write a new page or expand an existing one, the questions people ask
        and the kind of page that fits."""
        return await w.run("content_gaps", None, lambda user, grt: sc.gaps(grt, site, days, min_impressions, max_ideas))

    @mcp.tool(annotations=READ_ONLY)
    async def content_brief(
        site: Site,
        topic: Annotated[str, Field(description="The main search or topic, e.g. 'desert safari prices'.")],
        days: Annotated[int, Field(ge=28, le=480)] = 90,
    ) -> dict[str, Any]:
        """A brief for a new or improved page: whether to improve an existing page or write a new one, the searches
        and questions to cover, terms to use, an outline, and writing guidelines for Google and AI answers. Then
        draft it and save with wp_create_draft or wp_edit_content."""
        return await w.run("content_brief", None, lambda user, grt: sc.brief(grt, site, topic, days))

    @mcp.tool(annotations=READ_ONLY)
    async def ai_readiness_audit(
        url: Annotated[str, Field(description="The site's home page, https://...")],
        max_pages: Annotated[int, Field(ge=5, le=100)] = 25,
    ) -> dict[str, Any]:
        """How ready a site is to be found and quoted by ChatGPT search, Google AI Overviews, Perplexity and Copilot:
        crawler access, answer-first content, FAQs, business schema, dates and authors, JavaScript-only content,
        Bing verification. A 0-100 score, fixes in order, and how to measure AI visibility."""
        return await w.run("ai_readiness_audit", None, lambda user, grt: sc.ai_readiness(url, max_pages))

    return sc
