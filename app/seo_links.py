"""Zyppia SEO, phase 3: backlink opportunities from free data.

There is no free backlink index, so this works the way an outreach person does by hand, only faster:
- search the web (Brave Search API: about 1,000 free searches a month) for pages that could link to the site:
  resource pages, "write for us" pages, niche and local directories, "best ..." round-ups;
- open each page with the connector's own crawler to check it is live, whether it already links to the site,
  and how to reach its owner;
- find pages that mention the brand without linking (unlinked mentions), and dead links on resource pages the site
  could replace (broken link building);
- draft the outreach email for a person to send. Nothing is ever sent, posted or bought.

Search results are used for this answer only and are not stored (Brave's terms).
"""

from __future__ import annotations

import re
import time
from typing import Annotated, Any, Literal
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import Field

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import seo_crawl
from .ads import AdsError
from .config import Settings
from .research import check_url
from .seo_content import STOP, words
from .writes import Writer

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
BRAVE = "https://api.search.brave.com/res/v1/web/search"
NO_KEY = ("Finding link opportunities searches the web with the Brave Search API, and this server has no key yet. "
          "Make a free one (DEPLOY.md, Phase 9) and run 'bash seo.sh'. Until then, give page addresses directly "
          "(urls) and the tools still check them.")
MAX_SEARCHES = 12
CHECK_BUDGET = 150  # seconds of page checks per call

# Sites that are never link prospects: social networks, marketplaces, search engines, giant publishers.
PLATFORMS = {
    "facebook.com", "instagram.com", "youtube.com", "linkedin.com", "twitter.com", "x.com", "tiktok.com",
    "pinterest.com", "reddit.com", "quora.com", "wikipedia.org", "amazon.com", "google.com", "bing.com",
    "apple.com", "microsoft.com", "medium.com", "tripadvisor.com", "booking.com", "yelp.com", "github.com",
    "daraz.pk", "aliexpress.com", "alibaba.com", "ebay.com", "etsy.com", "threads.net", "whatsapp.com", "t.me",
}

# What each kind of prospect looks like in search, and why it can link.
KINDS: dict[str, dict[str, Any]] = {
    "resource_page": {
        "queries": ['{kw} "useful links"', '{kw} intitle:resources', '{kw} "helpful resources"'],
        "why": "A page that lists useful sites on the topic: ask to be added, or to replace a dead link.",
        "weight": 3,
    },
    "guest_post": {
        "queries": ['{kw} "write for us"', '{kw} "guest post" guidelines', '{kw} "submit an article"'],
        "why": "Accepts articles from outside writers: pitch a genuinely useful article with one natural link.",
        "weight": 3,
    },
    "directory": {
        "queries": ['{kw} directory "add your business"', '{kw} "submit your site"', '{kw} "list your business"'],
        "why": "A niche or local directory: a listing is quick. Only worth it if real customers use it.",
        "weight": 2,
    },
    "roundup": {
        "queries": ['best {kw}', 'top {kw} {where}'],
        "why": "A 'best ...' list that ranks for the topic: ask to be reviewed or included, with a reason.",
        "weight": 2,
    },
}

EMAIL = re.compile(r"(?<![\w.])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}(?![\w.])")
NOT_EMAIL = re.compile(r"\.(png|jpe?g|gif|webp|svg|css|js)$|^(example|email|name|user|you)@|@(example|domain|sentry|"
                       r"wixpress|2x)\.", re.I)
CONTACT_HINT = re.compile(r"contact|about|write-for-us|write for us|contribute|advertis|submit|team", re.I)

# Free places most businesses can get a link or citation from. Checked by a person before use.
FREE_SOURCES: list[dict[str, str]] = [
    {"name": "Google Business Profile", "url": "https://business.google.com", "type": "profile",
     "note": "The most important free listing for a local business; its website link is followed by Google Maps."},
    {"name": "Bing Places", "url": "https://www.bingplaces.com", "type": "profile",
     "note": "Feeds Bing, Copilot and DuckDuckGo maps; can import from Google Business Profile."},
    {"name": "Apple Business Connect", "url": "https://businessconnect.apple.com", "type": "profile",
     "note": "Apple Maps and Siri listing."},
    {"name": "Facebook, Instagram, LinkedIn, YouTube, Pinterest profiles", "url": "", "type": "profile",
     "note": "Same name, address, phone and website everywhere; link back to the site from each. Mostly nofollow, "
             "but they help Google and AI assistants connect the brand to the site (add them to sameAs schema)."},
    {"name": "Trustpilot", "url": "https://business.trustpilot.com", "type": "reviews",
     "note": "Free business profile with a link; reviews also show up in AI answers."},
    {"name": "Crunchbase", "url": "https://www.crunchbase.com", "type": "profile",
     "note": "Free company profile; useful for brands and startups."},
    {"name": "Qwoted", "url": "https://www.qwoted.com", "type": "journalist_requests",
     "note": "Journalists ask for expert quotes; answering well earns links from news sites. Free tier."},
    {"name": "Featured", "url": "https://featured.com", "type": "journalist_requests",
     "note": "Answer expert questions that get published on partner sites. Free tier."},
    {"name": "SourceBottle", "url": "https://www.sourcebottle.com", "type": "journalist_requests",
     "note": "Free media call-outs (strongest in Australia, UK, US)."},
    {"name": "Suppliers, partners, brands you stock, associations", "url": "", "type": "relationships",
     "note": "Ask the brands you sell, suppliers, event organisers and trade bodies for a link from their "
             "'where to buy', 'partners' or 'members' page. Often the easiest strong links."},
]


def domain(url: str) -> str:
    u = url if "://" in url else "https://" + url
    return (urlparse(u).hostname or "").lower().removeprefix("www.")


def is_platform(host: str) -> bool:
    return any(host == p or host.endswith("." + p) for p in PLATFORMS)


def contacts(html: str, url: str) -> dict[str, Any]:
    emails = []
    for m in EMAIL.findall(html.replace("mailto:", " ")):
        e = m.strip(".").lower()
        if not NOT_EMAIL.search(e) and e not in emails:
            emails.append(e)
    page = seo_crawl.parse(html, url)
    pages = []
    for l in page["internal_links"]:
        if CONTACT_HINT.search(l["url"]) or CONTACT_HINT.search(l["anchor"] or ""):
            if l["url"] not in pages:
                pages.append(l["url"])
    return {"emails": emails[:5], "contact_pages": pages[:4]}


class Search:
    """Brave Search API (web results only)."""

    def __init__(self, key: str | None, http=None):
        self.key = key
        self.http = http or httpx.request
        self.used = 0

    def __call__(self, q: str, country: str | None = None, count: int = 20) -> list[dict[str, str]]:
        if not self.key:
            raise AdsError(NO_KEY)
        params: dict[str, Any] = {"q": q, "count": count, "result_filter": "web", "safesearch": "moderate"}
        if country:
            params["country"] = country.upper()
        headers = {"Accept": "application/json", "X-Subscription-Token": self.key}
        r = self.http("GET", BRAVE, params=params, headers=headers, timeout=20)
        if r.status_code == 422 and country:  # a country Brave doesn't support: search everywhere instead
            params.pop("country")
            r = self.http("GET", BRAVE, params=params, headers=headers, timeout=20)
        self.used += 1
        if r.status_code in (401, 403):
            raise AdsError("The Brave Search API key was refused. Check it (DEPLOY.md, Phase 9) and run 'bash seo.sh'.")
        if r.status_code == 402 or r.status_code == 429:
            raise AdsError("The Brave Search API's monthly free credit is used up (or too many searches at once). "
                           "It resets monthly; try again later or add credit in the Brave API dashboard.")
        if r.status_code >= 400:
            raise AdsError(f"Brave Search API error {r.status_code}.")
        out = []
        for x in (r.json().get("web") or {}).get("results") or []:
            if x.get("url", "").startswith(("http://", "https://")):
                out.append({"url": x["url"], "title": x.get("title", ""), "snippet": re.sub(
                    r"<[^>]+>", "", x.get("description", ""))[:300]})
        return out


class Links:
    def __init__(self, search: Search, fetch=None):
        self.search = search
        self.fetch = fetch or seo_crawl.safe_fetch

    # ------------------------------------------------------------- checking a page

    def inspect(self, url: str, site_host: str, brands: list[str] | None = None) -> dict[str, Any]:
        f = self.fetch(url)
        out: dict[str, Any] = {"url": url, "status": f["status"]}
        if f["status"] != 200 or not f["body"]:
            out["live"] = False
            return out
        page = seo_crawl.parse(f["body"], f["final_url"])
        to_site = [l for l in page["external_links"] if domain(l["url"]) == site_host]
        out.update({
            "live": True, "title": page["title"][:140], "noindex": page["noindex"],
            "links_to_site": bool(to_site),
            "link_to_site": ({"url": to_site[0]["url"], "anchor": to_site[0]["anchor"],
                              "nofollow": to_site[0]["nofollow"]} if to_site else None),
            "external_links": len(page["external_links"]),
            **contacts(f["body"], f["final_url"]),
        })
        if brands:
            text = re.sub(r"<[^>]+>", " ", f["body"]).lower()
            hit = next((b for b in brands if b.lower() in text), None)
            out["mentions_brand"] = bool(hit)
            if hit:
                i = text.find(hit.lower())
                out["mention"] = " ".join(text[max(0, i - 120):i + len(hit) + 120].split())
        return out

    # ------------------------------------------------------------- prospects

    def prospects(self, site: str, keywords: list[str], kinds: list[str], country: str | None, where: str,
                  max_results: int, check_pages: int, exclude: list[str]) -> dict[str, Any]:
        host = domain(site)
        if not host or not keywords:
            raise AdsError("Give the site and 1 to 5 keywords that describe it, e.g. 'leather shoes', 'Karachi'.")
        skip = {host, *(domain(e) for e in exclude)}
        found: dict[str, dict[str, Any]] = {}
        searches = 0
        for kind in kinds:
            for kw in keywords[:5]:
                for tpl in KINDS[kind]["queries"]:
                    if searches >= MAX_SEARCHES:
                        break
                    q = tpl.format(kw=kw, where=where or "").strip()
                    searches += 1
                    for rank, r in enumerate(self.search(q, country)):
                        h = domain(r["url"])
                        if not h or h in skip or is_platform(h) or h.endswith((".gov", ".gov.pk")):
                            continue
                        cur = found.get(h)
                        score = KINDS[kind]["weight"] * 10 - rank
                        if cur is None or score > cur["_score"]:
                            found[h] = {"domain": h, "url": r["url"], "title": r["title"], "snippet": r["snippet"],
                                        "kind": kind, "why": KINDS[kind]["why"], "found_by": q, "_score": score}
                        found[h].setdefault("_hits", 0)
                        found[h]["_hits"] += 1
        rows = sorted(found.values(), key=lambda x: -(x["_score"] + 3 * x["_hits"]))[:max_results]
        t0 = time.monotonic()
        for row in rows[:check_pages]:
            if time.monotonic() - t0 > CHECK_BUDGET:
                break
            row["check"] = self.inspect(row["url"], host)
        for row in rows:
            row.pop("_score"), row.pop("_hits")
        live = [r for r in rows if r.get("check", {}).get("live", True)]
        already = [r["domain"] for r in rows if r.get("check", {}).get("links_to_site")]
        return {
            "site": host, "searches_used": searches, "prospects": [r for r in live if r["domain"] not in already],
            "already_link_to_you": already,
            "dead_or_blocked": [r["url"] for r in rows if not r.get("check", {}).get("live", True)],
            "next_steps": [
                "Open each prospect and judge it as a customer would: real audience, on-topic, not a link farm.",
                "Skip any page that asks for payment for a 'dofollow' link: paid links break Google's spam policies.",
                "Use outreach_draft for the ones worth it; a person sends the email.",
            ],
            "note": "Ranked by kind and how often the site came up. Search results aren't stored.",
        }

    # ------------------------------------------------------------- unlinked mentions

    def unlinked_mentions(self, site: str, brands: list[str], country: str | None, max_pages: int) -> dict[str, Any]:
        host = domain(site)
        brands = [b.strip() for b in brands if b and len(b.strip()) >= 3] or [host.split(".")[0]]
        seen: dict[str, dict[str, str]] = {}
        searches = 0
        for b in brands[:3]:
            for q in (f'"{b}" -site:{host}', f'"{b}" review -site:{host}'):
                searches += 1
                for r in self.search(q, country):
                    h = domain(r["url"])
                    if h and h != host and not h.endswith("." + host) and not is_platform(h) and r["url"] not in seen:
                        seen[r["url"]] = r
        unlinked, linked, t0 = [], [], time.monotonic()
        for url, r in list(seen.items())[:max_pages]:
            if time.monotonic() - t0 > CHECK_BUDGET:
                break
            c = self.inspect(url, host, brands)
            if not c.get("live") or not c.get("mentions_brand"):
                continue
            row = {"url": url, "domain": domain(url), "title": c.get("title") or r["title"], "mention": c.get("mention"),
                   "emails": c.get("emails"), "contact_pages": c.get("contact_pages")}
            (linked if c["links_to_site"] else unlinked).append(row)
        return {
            "site": host, "brand_names": brands, "searches_used": searches, "unlinked_mentions": unlinked,
            "already_linked": [r["url"] for r in linked],
            "tip": "These people already know the brand: a short, friendly note asking to link the name to the site "
                   "has the best reply rate of any outreach (outreach_draft with kind='mention').",
        }

    # ------------------------------------------------------------- broken links

    def link_status(self, url: str) -> int:
        try:
            u = check_url(url)
        except AdsError:
            return 0  # no longer resolves: dead
        try:
            with httpx.Client(timeout=10, follow_redirects=True, headers={"User-Agent": seo_crawl.USER_AGENT}) as c:
                r = c.head(u)
                if r.status_code in (405, 403, 400, 501):
                    r = c.get(u)
                return r.status_code
        except httpx.HTTPError:
            return 0

    def broken_links(self, site: str, keywords: list[str], urls: list[str], country: str | None, max_pages: int,
                     max_links: int, status=None) -> dict[str, Any]:
        status = status or self.link_status
        host = domain(site)
        pages = list(dict.fromkeys(urls))
        searches = 0
        if not pages:
            for kw in keywords[:3]:
                for tpl in KINDS["resource_page"]["queries"][:2]:
                    searches += 1
                    for r in self.search(tpl.format(kw=kw), country):
                        h = domain(r["url"])
                        if h != host and not is_platform(h) and r["url"] not in pages:
                            pages.append(r["url"])
        pages = pages[:max_pages]
        own = self._own_pages(site)
        found, checked, t0 = [], 0, time.monotonic()
        for p in pages:
            f = self.fetch(p)
            if f["status"] != 200 or not f["body"]:
                continue
            parsed = seo_crawl.parse(f["body"], f["final_url"])
            links_here = [l for l in parsed["external_links"] if not is_platform(domain(l["url"]))
                          and domain(l["url"]) != host]
            for l in links_here[:40]:
                if checked >= max_links or time.monotonic() - t0 > CHECK_BUDGET:
                    break
                checked += 1
                code = status(l["url"])
                if code == 0 or code in (404, 410):
                    found.append({
                        "page": f["final_url"], "page_title": parsed["title"][:120], "dead_link": l["url"],
                        "anchor": l["anchor"], "status": code or "site gone",
                        "your_replacement": self._match(l, own),
                        **contacts(f["body"], f["final_url"]),
                    })
        return {
            "site": host, "searches_used": searches, "pages_checked": len(pages), "links_checked": checked,
            "broken_links": found,
            "tip": "Tell the owner about the dead link (helpful first), then suggest your page as a replacement. If no "
                   "page of yours fits, a page that covers what the dead one did can earn every link it had.",
        }

    def _own_pages(self, site: str) -> list[tuple[str, set[str]]]:
        home = site if site.startswith("http") else "https://" + domain(site) + "/"
        try:
            crawl = seo_crawl.crawl(home, 40, keep_pages=True)
        except AdsError:
            return []
        out = []
        for u, p in (crawl.get("_pages") or {}).items():
            if p.get("status") == 200 and p.get("title"):
                out.append((u, words(p["title"] + " " + " ".join(p.get("h1") or []) + " " + urlparse(u).path)))
        return out

    @staticmethod
    def _match(link: dict[str, Any], own: list[tuple[str, set[str]]]) -> str | None:
        want = words((link.get("anchor") or "") + " " + urlparse(link["url"]).path.replace("-", " ").replace("/", " "))
        want -= STOP
        best, score = None, 0
        for u, ws in own:
            s = len(want & ws)
            if s > score:
                best, score = u, s
        return best if score >= 1 else None

    # ------------------------------------------------------------- free sources, outreach, checks

    def free_sources(self, site: str, niche: str, country: str | None, where: str) -> dict[str, Any]:
        host = domain(site)
        searched: list[dict[str, Any]] = []
        searches = 0
        if self.search.key:
            for q in (f'{niche} directory {where}'.strip(), f'"business directory" {where or niche}'.strip(),
                      f'{niche} association {where}'.strip()):
                searches += 1
                for r in self.search(q, country)[:10]:
                    h = domain(r["url"])
                    if h != host and not is_platform(h) and all(s["domain"] != h for s in searched):
                        searched.append({"domain": h, "url": r["url"], "title": r["title"], "found_by": q})
        return {
            "site": host, "start_here": FREE_SOURCES, "local_and_niche_found": searched[:20],
            "searches_used": searches,
            "rules": [
                "Use the exact same business name, address, phone and website on every listing.",
                "Skip directories with no real visitors, pages of thousands of unrelated links, or paid 'dofollow' "
                "packages: they don't help and can hurt.",
                "Keep a list of what was submitted; link_check confirms which listings went live.",
            ],
            **({} if self.search.key else {"note": NO_KEY}),
        }

    def outreach(self, prospect_url: str, site: str, kind: str, your_page: str | None, dead_link: str | None,
                 sender: str | None) -> dict[str, Any]:
        host = domain(site)
        f = self.fetch(prospect_url)
        if f["status"] != 200 or not f["body"]:
            raise AdsError(f"{prospect_url} didn't open (status {f['status']}), so there's nothing to write about.")
        page = seo_crawl.parse(f["body"], f["final_url"])
        c = contacts(f["body"], f["final_url"])
        author = ""
        m = re.search(r'<meta[^>]+name=["\']author["\'][^>]+content=["\']([^"\']+)', f["body"], re.I)
        if m:
            author = m.group(1).strip()
        greet = f"Hi {author.split()[0]}," if author else "Hi,"
        title = page["title"] or domain(prospect_url)
        me = sender or "[your name]"
        mine = your_page or f"https://{host}/"
        bodies = {
            "mention": (f"Quick thank-you: '{title}'",
                        f"{greet}\n\nThanks for mentioning us in \"{title}\" ({f['final_url']}). We really appreciate it.\n\n"
                        f"Would you be open to linking our name to {mine}? It helps your readers find us "
                        f"directly.\n\nEither way, thanks again.\n{me}"),
            "broken": (f"A broken link on '{title}'",
                       f"{greet}\n\nI was reading \"{title}\" and noticed the link to {dead_link or '[dead link]'} no "
                       f"longer works.\n\nIf you're looking for a replacement, {mine} covers the same ground"
                       f" [one line on why it's useful]. Happy to help either way.\n\n{me}"),
            "resource": (f"A resource for '{title}'",
                         f"{greet}\n\nI found your list \"{title}\" while looking for [topic]. It's genuinely useful.\n\n"
                         f"We published {mine}, which [what it gives the reader that the list doesn't have yet]. If you "
                         f"think it fits, it might be a good addition.\n\nThanks for keeping the list up to date.\n{me}"),
            "guest_post": (f"Article idea for {domain(prospect_url)}",
                           f"{greet}\n\nI've read your guidelines and some recent posts like \"{title}\".\n\nThree ideas "
                           f"your readers might like:\n1. [idea]\n2. [idea]\n3. [idea]\n\nI'd write it from first-hand "
                           f"experience at {host}, with one relevant link back where it helps the reader.\n\n{me}"),
            "roundup": (f"For your '{title}' list",
                        f"{greet}\n\nI saw \"{title}\". We're {host} [one line on what makes you different].\n\nIf you "
                        f"update the list, we'd be glad to send details, photos or a sample for an honest review.\n\n{me}"),
        }
        subject, body = bodies[kind]
        return {
            "to": c["emails"][:2] or None, "contact_pages": c["contact_pages"], "prospect": f["final_url"],
            "prospect_title": title, "author": author or None, "subject": subject, "body": body,
            "already_links_to_you": any(domain(l["url"]) == host for l in page["external_links"]),
            "rules": ["Fill every [bracket] with something specific to this page; never send a template as is.",
                      "A person sends it from their own mailbox. Don't offer money for a link.",
                      "One polite follow-up after a week at most."],
        }

    def link_check(self, site: str, urls: list[str]) -> dict[str, Any]:
        host = domain(site)
        rows = []
        for u in urls[:30]:
            c = self.inspect(u, host)
            rows.append({"url": u, "live": c.get("live", False), "status": c["status"],
                         "links_to_site": c.get("links_to_site", False), "link": c.get("link_to_site"),
                         "page_noindex": c.get("noindex")})
        live = sum(1 for r in rows if r["links_to_site"])
        return {"site": host, "checked": len(rows), "linking": live, "pages": rows,
                "note": "nofollow links still send visitors and help AI assistants connect the brand, but pass less "
                        "ranking value."}


Kind = Literal["resource_page", "guest_post", "directory", "roundup"]
SiteArg = Annotated[str, Field(description="The website, e.g. zwore.pk")]
Country = Annotated[str | None, Field(description="Two-letter country for search results, e.g. PK, AE, GB, US.")]


def register_link_tools(mcp: FastMCP, w: Writer, settings: Settings) -> Links:
    links = Links(Search(getattr(settings, "brave_api_key", None)))

    @mcp.tool(annotations=READ_ONLY)
    async def link_prospects(
        site: SiteArg,
        keywords: Annotated[list[str], Field(description="1-5 topics the site is about, e.g. ['leather shoes', 'men shoes pakistan'].")],
        kinds: Annotated[list[Kind] | None, Field(description="Default: all four kinds.")] = None,
        country: Country = None,
        where: Annotated[str, Field(description="City or country words for round-ups, e.g. 'Pakistan' or 'Dubai'.")] = "",
        exclude: Annotated[list[str] | None, Field(description="Competitors or sites to leave out.")] = None,
        max_results: Annotated[int, Field(ge=5, le=60)] = 30,
        check_pages: Annotated[int, Field(ge=0, le=30, description="How many to open and check (live, links already, contacts).")] = 15,
    ) -> dict[str, Any]:
        """Free backlink opportunities: resource pages, 'write for us' pages, niche/local directories and 'best ...'
        round-ups on the site's topics, from web search. Each is opened to check it's live, whether it already
        links to the site, and contact emails/pages. Up to 12 searches per call (Brave Search API free credit)."""
        return await w.run("link_prospects", None, lambda user, grt: links.prospects(
            site, keywords, kinds or list(KINDS), country, where, max_results, check_pages, exclude or []))

    @mcp.tool(annotations=READ_ONLY)
    async def unlinked_mentions(
        site: SiteArg,
        brand_names: Annotated[list[str] | None, Field(description="Brand, product or founder names. Default: the domain name.")] = None,
        country: Country = None,
        max_pages: Annotated[int, Field(ge=5, le=40)] = 20,
    ) -> dict[str, Any]:
        """Pages that mention the brand but don't link to the site: the easiest links to win. Each page is opened
        to confirm the mention and the missing link, with the sentence and contact details."""
        return await w.run("unlinked_mentions", None, lambda user, grt: links.unlinked_mentions(
            site, brand_names or [], country, max_pages))

    @mcp.tool(annotations=READ_ONLY)
    async def broken_link_opportunities(
        site: SiteArg,
        keywords: Annotated[list[str] | None, Field(description="Topics to find resource pages for (used when urls is empty).")] = None,
        urls: Annotated[list[str] | None, Field(description="Pages to check instead of searching, e.g. from link_prospects.")] = None,
        country: Country = None,
        max_pages: Annotated[int, Field(ge=1, le=20)] = 8,
        max_links: Annotated[int, Field(ge=10, le=200)] = 120,
    ) -> dict[str, Any]:
        """Broken link building: dead outbound links on other sites' resource pages, with the page of this site
        that could replace each one, and who to contact."""
        return await w.run("broken_link_opportunities", None, lambda user, grt: links.broken_links(
            site, keywords or [], urls or [], country, max_pages, max_links))

    @mcp.tool(annotations=READ_ONLY)
    async def free_link_sources(
        site: SiteArg,
        niche: Annotated[str, Field(description="What the business does, e.g. 'shoe store' or 'travel agency'.")],
        country: Country = None,
        where: Annotated[str, Field(description="City or country, e.g. 'Pakistan' or 'Dubai'.")] = "",
    ) -> dict[str, Any]:
        """Free places to get links and citations: business profiles, review sites, journalist-request platforms,
        partner and supplier pages, plus local and niche directories found by search for this country."""
        return await w.run("free_link_sources", None, lambda user, grt: links.free_sources(site, niche, country, where))

    @mcp.tool(annotations=READ_ONLY)
    async def outreach_draft(
        prospect_url: Annotated[str, Field(description="The page you want a link from.")],
        site: SiteArg,
        kind: Literal["mention", "broken", "resource", "guest_post", "roundup"],
        your_page: Annotated[str | None, Field(description="The page of yours to suggest.")] = None,
        dead_link: Annotated[str | None, Field(description="For kind='broken': the dead link on their page.")] = None,
        sender: Annotated[str | None, Field(description="Name and role to sign with.")] = None,
    ) -> dict[str, Any]:
        """A personalised outreach email draft (subject, body, who to send it to) from the prospect page. Never
        sends anything: rewrite the [brackets] with specifics, then a person sends it from their own mailbox."""
        return await w.run("outreach_draft", None, lambda user, grt: links.outreach(
            prospect_url, site, kind, your_page, dead_link, sender))

    @mcp.tool(annotations=READ_ONLY)
    async def link_check(
        site: SiteArg,
        urls: Annotated[list[str], Field(description="Pages that should link to the site (outreach wins, listings), up to 30.")],
    ) -> dict[str, Any]:
        """Checks pages that should link to the site: live, linking or not, the anchor text and nofollow. Use it to
        track outreach and listings."""
        return await w.run("link_check", None, lambda user, grt: links.link_check(site, urls))

    return links
