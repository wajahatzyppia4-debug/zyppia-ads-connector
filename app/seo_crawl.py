"""Zyppia SEO: reading a client's website like a search engine does.

site_crawl walks a site from its home page and sitemap and finds on-page problems (titles, descriptions,
headings, canonicals, noindex, thin pages, broken links, weak internal linking, missing schema) and checks
robots.txt for search and AI crawlers. page_audit looks at one page in depth, optionally against the search
it should rank for. cwv_report reads Core Web Vitals from Google's PageSpeed Insights.

Only public addresses are read (research.check_url guards every hop), pages are size and time limited, and the
site's robots.txt is respected.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

import httpx

from .ads import AdsError
from .research import MAX_PAGE_BYTES, check_url

USER_AGENT = "Mozilla/5.0 (compatible; ZyppiaSEOConnector/1.0)"
ROBOTS_AGENT = "ZyppiaSEOConnector"
SKIP_EXT = re.compile(r"\.(jpe?g|png|gif|webp|avif|svg|ico|pdf|zip|rar|gz|mp4|mp3|webm|mov|avi|docx?|xlsx?|pptx?|"
                      r"css|js|json|xml|txt|woff2?|ttf|eot)$", re.I)
CRAWLERS = {
    "Googlebot": "Google Search",
    "Bingbot": "Bing (also feeds Copilot and ChatGPT search)",
    "OAI-SearchBot": "ChatGPT search results",
    "ChatGPT-User": "ChatGPT reading a page a person asked about",
    "GPTBot": "OpenAI model training",
    "Google-Extended": "Gemini training and grounding (not Google Search)",
    "PerplexityBot": "Perplexity answers",
    "ClaudeBot": "Anthropic Claude",
}
TIME_BUDGET = 200  # seconds a crawl may run before it stops and reports what it found


# --------------------------------------------------------------------- fetching


def fetch(url: str, timeout: float = 12.0, want: str = "html") -> dict[str, Any]:
    """GET a public address, following up to 5 redirects (each checked). Never raises for HTTP errors:
    returns status, final url, redirect chain, content type, body text (HTML or XML) and time taken."""
    current = check_url(url)
    chain: list[str] = []
    t0 = time.monotonic()
    with httpx.Client(timeout=timeout, follow_redirects=False, headers={"User-Agent": USER_AGENT}) as http:
        for _ in range(6):
            with http.stream("GET", current) as resp:
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                    chain.append(f"{resp.status_code} {current}")
                    current = check_url(urljoin(current, resp.headers["location"]))
                    continue
                ctype = resp.headers.get("content-type", "")
                body = ""
                ok_type = ("html" in ctype) if want == "html" else ("xml" in ctype or "text" in ctype or want == "any")
                if resp.status_code < 400 and ok_type:
                    raw = b""
                    for chunk in resp.iter_bytes():
                        raw += chunk
                        if len(raw) > MAX_PAGE_BYTES:
                            break
                    body = raw.decode(resp.encoding or "utf-8", errors="replace")
                return {"url": url, "final_url": current, "status": resp.status_code, "redirects": chain,
                        "content_type": ctype, "body": body, "ms": int((time.monotonic() - t0) * 1000),
                        "x_robots": resp.headers.get("x-robots-tag", "")}
    return {"url": url, "final_url": current, "status": 0, "redirects": chain, "content_type": "", "body": "",
            "ms": int((time.monotonic() - t0) * 1000), "x_robots": "", "error": "too many redirects"}


def safe_fetch(url: str, want: str = "html") -> dict[str, Any]:
    try:
        return fetch(url, want=want)
    except AdsError as e:
        return {"url": url, "final_url": url, "status": 0, "redirects": [], "content_type": "", "body": "", "ms": 0,
                "x_robots": "", "error": str(e)}
    except httpx.HTTPError as e:
        return {"url": url, "final_url": url, "status": 0, "redirects": [], "content_type": "", "body": "", "ms": 0,
                "x_robots": "", "error": f"could not connect ({type(e).__name__})"}


def norm(url: str) -> str:
    """One spelling per page: no fragment, lower-case host, no default port, '/' for an empty path."""
    url = urldefrag(url)[0]
    u = urlparse(url)
    path = u.path or "/"
    q = f"?{u.query}" if u.query else ""
    return f"{u.scheme.lower()}://{(u.hostname or '').lower()}{path}{q}"


def same_site(a: str, b: str) -> bool:
    ha, hb = (urlparse(a).hostname or "").lower(), (urlparse(b).hostname or "").lower()
    return ha.removeprefix("www.") == hb.removeprefix("www.")


# --------------------------------------------------------------------- parsing


class PageParser(HTMLParser):
    """Everything on-page SEO cares about, in one pass."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta: dict[str, str] = {}
        self.canonical = ""
        self.lang = ""
        self.hreflang: list[str] = []
        self.headings: list[tuple[str, str]] = []
        self.links: list[tuple[str, str, bool]] = []  # (href, anchor text, nofollow)
        self.images: list[tuple[str, str | None]] = []  # (src, alt)
        self.jsonld: list[str] = []
        self.paragraphs: list[str] = []
        self.words = 0
        self._stack: list[str] = []
        self._skip = 0
        self._buf: list[str] = []
        self._anchor: list[str] | None = None
        self._href: tuple[str, bool] | None = None
        self._in_jsonld = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang", "")
        if tag in ("script", "style", "noscript", "template", "svg"):
            self._skip += 1
            self._in_jsonld = tag == "script" and "ld+json" in a.get("type", "").lower()
        if tag == "meta":
            key = (a.get("name") or a.get("property") or a.get("http-equiv") or "").lower()
            if key and key not in self.meta:
                self.meta[key] = a.get("content", "").strip()
        if tag == "link":
            rel = a.get("rel", "").lower().split()
            if "canonical" in rel and not self.canonical:
                self.canonical = a.get("href", "").strip()
            if "alternate" in rel and a.get("hreflang"):
                self.hreflang.append(a["hreflang"])
        if tag == "a" and a.get("href"):
            self._href = (a["href"].strip(), "nofollow" in a.get("rel", "").lower())
            self._anchor = []
        if tag == "img":
            self.images.append((a.get("src") or a.get("data-src") or "", a.get("alt") if "alt" in a else None))
        if tag in ("h1", "h2", "h3", "p", "li", "title"):
            self._buf = []
        self._stack.append(tag)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template", "svg") and self._skip:
            self._skip -= 1
            self._in_jsonld = False
        if tag == "a" and self._href is not None:
            self.links.append((self._href[0], " ".join(" ".join(self._anchor or []).split()), self._href[1]))
            self._href, self._anchor = None, None
        text = " ".join(" ".join(self._buf).split())
        if tag == "title" and not self.title:
            self.title = text
        elif tag in ("h1", "h2", "h3") and text:
            self.headings.append((tag, text))
        elif tag == "p" and text and len(self.paragraphs) < 200:
            self.paragraphs.append(text)
        if tag in ("h1", "h2", "h3", "p", "li", "title"):
            self._buf = []
        if self._stack and self._stack[-1] == tag:
            self._stack.pop()

    def handle_data(self, data):
        if self._in_jsonld:
            self.jsonld.append(data)
            return
        if self._skip:
            return
        self._buf.append(data)
        if self._anchor is not None:
            self._anchor.append(data)
        if not (self._stack and self._stack[-1] == "title"):
            self.words += len(data.split())

    def schema_types(self) -> list[str]:
        found: list[str] = []

        def walk(node):
            if isinstance(node, dict):
                t = node.get("@type")
                for x in t if isinstance(t, list) else [t]:
                    if isinstance(x, str) and x not in found:
                        found.append(x)
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)

        for block in self.jsonld:
            try:
                walk(json.loads(block))
            except ValueError:
                continue
        return found


def parse(html: str, url: str) -> dict[str, Any]:
    p = PageParser()
    try:
        p.feed(html)
        p.close()
    except Exception:  # broken HTML: keep whatever was read
        pass
    robots = (p.meta.get("robots", "") + "," + p.meta.get("googlebot", "")).lower()
    internal, external = [], []
    for href, text, nofollow in p.links:
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        full = norm(urljoin(url, href))
        if not full.startswith(("http://", "https://")):
            continue
        (internal if same_site(full, url) else external).append({"url": full, "anchor": text[:80], "nofollow": nofollow})
    canonical = norm(urljoin(url, p.canonical)) if p.canonical else ""
    return {
        "title": p.title,
        "description": p.meta.get("description", ""),
        "robots": robots.strip(","),
        "noindex": "noindex" in robots,
        "canonical": canonical,
        "lang": p.lang,
        "hreflang": p.hreflang[:20],
        "viewport": bool(p.meta.get("viewport")),
        "og_title": p.meta.get("og:title", ""),
        "h1": [t for h, t in p.headings if h == "h1"],
        "headings": p.headings[:60],
        "words": p.words,
        "paragraphs": p.paragraphs,
        "internal_links": internal,
        "external_links": external,
        "images": len(p.images),
        "images_missing_alt": sum(1 for _, alt in p.images if alt is None or not alt.strip()),
        "image_alts": [alt.strip() for _, alt in p.images if alt and alt.strip()][:200],
        "schema": p.schema_types(),
        "published": bool(p.meta.get("article:published_time") or any('"datePublished"' in b for b in p.jsonld)),
        "modified": bool(p.meta.get("article:modified_time") or any('"dateModified"' in b for b in p.jsonld)),
        "author": bool(p.meta.get("author") or any('"author"' in b for b in p.jsonld)),
        "same_as": any('"sameAs"' in b for b in p.jsonld),
        "bing_verified": bool(p.meta.get("msvalidate.01")),
        "html_bytes": len(html),
    }


# --------------------------------------------------------------------- robots.txt and sitemaps


def robots_report(home: str) -> dict[str, Any]:
    root = f"{urlparse(home).scheme}://{urlparse(home).netloc}"
    r = safe_fetch(root + "/robots.txt", want="any")
    rp = RobotFileParser()
    text = r["body"] if r["status"] == 200 else ""
    rp.parse(text.splitlines())
    sitemaps = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", text)
    access = {bot: {"allowed": rp.can_fetch(bot, root + "/"), "used_for": why} for bot, why in CRAWLERS.items()}
    llms = safe_fetch(root + "/llms.txt", want="any")
    return {
        "robots_txt": "found" if r["status"] == 200 else f"missing (status {r['status'] or r.get('error')})",
        "sitemaps_listed": sitemaps[:10],
        "crawler_access": access,
        "blocked_crawlers": [b for b, v in access.items() if not v["allowed"]],
        "llms_txt": llms["status"] == 200 and bool(llms["body"].strip()),
        "_parser": rp,
    }


def sitemap_urls(start: list[str], limit: int = 5000) -> tuple[list[str], list[str]]:
    """Page addresses from sitemaps (following sitemap indexes, at most 10 files). Returns (urls, problems)."""
    urls: list[str] = []
    problems: list[str] = []
    queue, seen = list(dict.fromkeys(start)), set()
    while queue and len(seen) < 10 and len(urls) < limit:
        sm = queue.pop(0)
        if sm in seen:
            continue
        seen.add(sm)
        r = safe_fetch(sm, want="any")
        if r["status"] != 200 or not r["body"]:
            problems.append(f"{sm}: status {r['status'] or r.get('error')}")
            continue
        try:
            root = ElementTree.fromstring(r["body"].encode("utf-8", errors="replace"))
        except ElementTree.ParseError:
            problems.append(f"{sm}: not valid XML")
            continue
        locs = [e.text.strip() for e in root.iter() if e.tag.endswith("loc") and e.text]
        if root.tag.endswith("sitemapindex"):
            queue += locs
        else:
            urls += locs
    return list(dict.fromkeys(norm(u) for u in urls))[:limit], problems


# --------------------------------------------------------------------- crawl

ISSUES = {
    # key: (severity, what it means, how to fix)
    "broken": ("high", "Page returns an error (4xx/5xx) or can't be reached",
               "Fix the page or 301-redirect it to the closest live page, and update links pointing to it."),
    "broken_links": ("high", "Internal links pointing to broken pages",
                     "Change each link to a live page (source pages are listed)."),
    "noindex": ("high", "Page tells Google not to index it (noindex)",
                "Remove noindex if this page should rank; if not, also drop it from the sitemap."),
    "sitemap_not_ok": ("high", "Sitemap lists pages that redirect, break or are noindex",
                       "Keep only live, indexable, canonical pages in the sitemap."),
    "missing_title": ("high", "No <title>", "Write a unique title of 30-60 characters with the main search term first."),
    "duplicate_title": ("medium", "Same title on several pages",
                        "Give each page its own title for its own search; merge pages that target the same one."),
    "missing_h1": ("medium", "No H1 heading", "Add one H1 that says what the page is about, using the main term."),
    "multiple_h1": ("low", "More than one H1", "Keep one H1; turn the others into H2s."),
    "missing_description": ("medium", "No meta description",
                            "Write 120-155 characters that answer the search and invite the click."),
    "duplicate_description": ("low", "Same meta description on several pages", "Write one per page."),
    "title_too_long": ("low", "Title longer than 60 characters (Google cuts it)", "Shorten to 60 characters."),
    "title_too_short": ("low", "Title shorter than 25 characters", "Add the service, place or benefit."),
    "description_too_long": ("low", "Meta description longer than 160 characters", "Shorten to about 155."),
    "thin_content": ("medium", "Indexable page with under 300 words",
                     "Expand with useful detail (FAQs, process, prices, proof) or merge it into a stronger page."),
    "canonical_elsewhere": ("medium", "Canonical points to a different page",
                            "Fine for true duplicates; otherwise make the canonical point to the page itself."),
    "missing_canonical": ("low", "No canonical tag", "Add a self-referencing canonical."),
    "redirected_links": ("low", "Internal links that go through a redirect",
                         "Link straight to the final address to save crawl and keep link value."),
    "weak_internal_links": ("medium", "Pages with 0-1 internal links pointing to them (from the pages crawled)",
                            "Link to them from related, stronger pages with descriptive anchor text."),
    "not_in_sitemap": ("low", "Indexable pages found by crawling that aren't in the sitemap",
                       "Add them to the sitemap (or noindex them if they shouldn't rank)."),
    "no_schema": ("low", "No structured data (JSON-LD)",
                  "Add schema that fits: Organization/LocalBusiness site-wide, Article, Product, Service, FAQPage."),
    "images_missing_alt": ("low", "Images without alt text", "Describe each meaningful image in its alt text."),
    "slow_response": ("medium", "Server took over 1.5 seconds to answer",
                      "Check hosting and caching; run cwv_report on the page for detail."),
    "no_viewport": ("medium", "No mobile viewport tag", "Add <meta name='viewport' content='width=device-width, initial-scale=1'>."),
}
SEV_ORDER = {"high": 0, "medium": 1, "low": 2}


def crawl(start_url: str, max_pages: int = 50, use_sitemap: bool = True, keep_pages: bool = False) -> dict[str, Any]:
    if not start_url.startswith(("http://", "https://")):
        start_url = "https://" + start_url.strip().strip("/")
    home = safe_fetch(start_url)
    if home["status"] == 0:
        raise AdsError(f"Couldn't read {start_url}: {home.get('error') or 'no answer'}.")
    base = norm(home["final_url"])
    robots = robots_report(base)
    rp: RobotFileParser = robots.pop("_parser")
    sm_urls: list[str] = []
    sm_problems: list[str] = []
    if use_sitemap:
        root = f"{urlparse(base).scheme}://{urlparse(base).netloc}"
        sm_urls, sm_problems = sitemap_urls(robots["sitemaps_listed"] or [root + "/sitemap.xml",
                                                                          root + "/sitemap_index.xml"])
    pages: dict[str, dict[str, Any]] = {}
    inlinks: dict[str, set[str]] = defaultdict(set)
    blocked: list[str] = []
    queue: list[str] = [base] + [u for u in sm_urls if same_site(u, base)]
    queued = set(queue)
    deadline = time.monotonic() + TIME_BUDGET

    def visit(url: str) -> tuple[str, dict[str, Any]]:
        r = home if url == base else safe_fetch(url)
        rec = {k: r[k] for k in ("status", "redirects", "ms")} | {"final_url": norm(r["final_url"]),
                                                                   "error": r.get("error")}
        if r["body"] and r["status"] < 400:
            rec |= parse(r["body"], r["final_url"])
            if "noindex" in r["x_robots"].lower():
                rec["noindex"] = True
        return url, rec

    with ThreadPoolExecutor(max_workers=8) as pool:
        while queue and len(pages) < max_pages and time.monotonic() < deadline:
            batch = []
            while queue and len(batch) + len(pages) < max_pages and len(batch) < 16:
                u = queue.pop(0)
                if not rp.can_fetch(ROBOTS_AGENT, u):
                    blocked.append(u)
                    continue
                batch.append(u)
            for url, rec in pool.map(visit, batch):
                pages[url] = rec
                for link in rec.get("internal_links") or []:
                    target = link["url"]
                    inlinks[target].add(url)
                    if target not in queued and not SKIP_EXT.search(urlparse(target).path):
                        queued.add(target)
                        queue.append(target)
    out = analyse(base, pages, inlinks, sm_urls, sm_problems, robots, blocked,
                  stopped_early=bool(queue) and len(pages) < max_pages)
    if keep_pages:  # for other tools (internal links, AI readiness); never returned to Claude as is
        out["_pages"], out["_inlinks"] = pages, inlinks
    return out


def analyse(base, pages, inlinks, sm_urls, sm_problems, robots, blocked, stopped_early=False) -> dict[str, Any]:
    found: dict[str, list[Any]] = defaultdict(list)
    by_final = {p["final_url"]: u for u, p in pages.items()}
    titles: dict[str, list[str]] = defaultdict(list)
    descs: dict[str, list[str]] = defaultdict(list)
    ok_pages = 0
    for url, p in pages.items():
        st = p["status"]
        if st == 0 or st >= 400:
            found["broken"].append(f"{url} ({st or p.get('error')})")
            sources = sorted(inlinks.get(url, set()))[:3]
            if sources:
                found["broken_links"].append({"broken": url, "linked_from": sources})
            continue
        if p["redirects"]:
            if inlinks.get(url):
                found["redirected_links"].append({"link": url, "goes_to": p["final_url"],
                                                  "linked_from": sorted(inlinks[url])[:3]})
            continue
        if "title" not in p:
            continue
        ok_pages += 1
        if p["ms"] > 1500:
            found["slow_response"].append(f"{url} ({p['ms']} ms)")
        if not p["viewport"]:
            found["no_viewport"].append(url)
        if p["noindex"]:
            found["noindex"].append(url)
            continue  # the rest only matters for pages meant to rank
        if p["canonical"] and p["canonical"].rstrip("/") != p["final_url"].rstrip("/"):
            found["canonical_elsewhere"].append(f"{url} -> {p['canonical']}")
            continue
        if not p["canonical"]:
            found["missing_canonical"].append(url)
        t = p["title"]
        if not t:
            found["missing_title"].append(url)
        else:
            titles[t.lower()].append(url)
            if len(t) > 60:
                found["title_too_long"].append(f"{url} ({len(t)} chars)")
            elif len(t) < 25:
                found["title_too_short"].append(f"{url} ('{t}')")
        d = p["description"]
        if not d:
            found["missing_description"].append(url)
        else:
            descs[d.lower()].append(url)
            if len(d) > 160:
                found["description_too_long"].append(f"{url} ({len(d)} chars)")
        if not p["h1"]:
            found["missing_h1"].append(url)
        elif len(p["h1"]) > 1:
            found["multiple_h1"].append(f"{url} ({len(p['h1'])} H1s)")
        if p["words"] < 300:
            found["thin_content"].append(f"{url} ({p['words']} words)")
        if not p["schema"]:
            found["no_schema"].append(url)
        if p["images_missing_alt"]:
            found["images_missing_alt"].append(f"{url} ({p['images_missing_alt']} of {p['images']})")
        if url != base and len(inlinks.get(url, set()) - {url}) <= 1:
            found["weak_internal_links"].append(f"{url} ({len(inlinks.get(url, set()) - {url})} links in)")
    for urls in titles.values():
        if len(urls) > 1:
            found["duplicate_title"].append(urls[:5])
    for urls in descs.values():
        if len(urls) > 1:
            found["duplicate_description"].append(urls[:5])
    sm_set = set(sm_urls)
    if sm_set:
        for u in sm_urls:
            p = pages.get(u)
            if p and (p["status"] >= 400 or p["status"] == 0 or p["redirects"] or p.get("noindex")):
                found["sitemap_not_ok"].append(f"{u} ({'noindex' if p.get('noindex') else p['redirects'][:1] or p['status']})")
        for u, p in pages.items():
            if p["status"] == 200 and not p["redirects"] and not p.get("noindex") and "title" in p \
                    and u not in sm_set and p["final_url"] not in sm_set:
                found["not_in_sitemap"].append(u)
    issues = []
    for key, items in found.items():
        sev, what, fix = ISSUES[key]
        issues.append({"issue": key, "severity": sev, "what": what, "pages_affected": len(items), "fix": fix,
                       "examples": items[:10]})
    issues.sort(key=lambda i: (SEV_ORDER[i["severity"]], -i["pages_affected"]))
    words = [p["words"] for p in pages.values() if "words" in p]
    out: dict[str, Any] = {
        "site": base,
        "pages_crawled": len(pages),
        "pages_ok": ok_pages,
        "sitemap": {"urls_found": len(sm_urls), "problems": sm_problems[:5]} if sm_urls or sm_problems
        else {"urls_found": 0, "note": "No sitemap found at robots.txt, /sitemap.xml or /sitemap_index.xml."},
        "robots": robots,
        "issue_count": sum(i["pages_affected"] for i in issues),
        "issues": issues,
        "averages": {"words_per_page": int(sum(words) / len(words)) if words else 0,
                     "response_ms": int(sum(p["ms"] for p in pages.values()) / len(pages)) if pages else 0},
        "schema_types_seen": Counter(t for p in pages.values() for t in p.get("schema") or []).most_common(10),
    }
    if blocked:
        out["blocked_by_robots_txt"] = blocked[:10]
    if stopped_early:
        out["note"] = ("Stopped at the time or page limit; more pages remain. Run again with a higher max_pages, or "
                       "audit key sections by starting from their address.")
    if robots["blocked_crawlers"]:
        out["ai_and_search_access"] = ("robots.txt blocks " + ", ".join(robots["blocked_crawlers"]) + ". Blocking "
                                       "OAI-SearchBot, Bingbot or PerplexityBot keeps the site out of those AI answers.")
    return out


# --------------------------------------------------------------------- one page in depth


def _has(term: str, text: str) -> bool:
    words = [w for w in re.findall(r"\w+", term.lower()) if len(w) > 2]
    low = text.lower()
    return bool(words) and all(w in low for w in words)


def audit_page(url: str, target_query: str | None = None, ranking_queries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    r = safe_fetch(url)
    if r["status"] == 0 or r["status"] >= 400:
        raise AdsError(f"{url} answered with {r['status'] or r.get('error')}, so it can't be audited.")
    if not r["body"]:
        raise AdsError(f"{url} isn't an HTML page ({r['content_type'] or 'unknown type'}).")
    p = parse(r["body"], r["final_url"])
    body_text = " ".join(p["paragraphs"])
    first = " ".join(body_text.split()[:100])
    checks: list[dict[str, Any]] = []

    def check(ok: bool, what: str, fix: str, weight: int = 1):
        checks.append({"ok": ok, "check": what, **({} if ok else {"fix": fix}), "_w": weight})

    check(bool(p["title"]) and 25 <= len(p["title"]) <= 60, f"Title is 25-60 characters ({len(p['title'])})",
          "Rewrite the title to 30-60 characters, main term first.", 2)
    check(bool(p["description"]) and 70 <= len(p["description"]) <= 160,
          f"Meta description is 70-160 characters ({len(p['description'])})", "Write a 120-155 character description.")
    check(len(p["h1"]) == 1, f"Exactly one H1 ({len(p['h1'])})", "Use one H1 that names the topic.", 2)
    check(not p["noindex"], "Page can be indexed", "Remove noindex if this page should rank.", 3)
    check(not p["canonical"] or p["canonical"].rstrip("/") == norm(r["final_url"]).rstrip("/"),
          "Canonical points to this page", "Make the canonical self-referencing (or this page won't rank itself).", 2)
    check(p["words"] >= 600, f"Enough depth ({p['words']} words)",
          "Add depth: answer follow-up questions, show process, prices, examples and proof.", 2)
    check(len([h for h in p["headings"] if h[0] == "h2"]) >= 3, "Clear structure (3+ H2 sections)",
          "Break the page into H2 sections that each answer one question.")
    check(len(p["internal_links"]) >= 5, f"Links to other pages on the site ({len(p['internal_links'])})",
          "Link to 5+ related pages with descriptive anchors.")
    check(bool(p["schema"]), f"Structured data ({', '.join(p['schema']) or 'none'})",
          "Add JSON-LD that fits the page (Service, Product, Article, FAQPage, LocalBusiness).")
    check(p["images_missing_alt"] == 0, f"Images have alt text ({p['images_missing_alt']} missing)",
          "Add descriptive alt text.")
    check(p["viewport"], "Mobile viewport tag", "Add a viewport meta tag.")
    questions = [t for _, t in p["headings"] if t.strip().endswith("?")]
    check(bool(questions) or "FAQPage" in p["schema"], "Answers questions people ask (question headings or FAQ)",
          "Add a short FAQ with the real questions from Search Console; it helps AI Overviews and ChatGPT quote you.")
    check(bool(p["paragraphs"]) and len(p["paragraphs"][0].split()) <= 60 and len(p["paragraphs"][0].split()) >= 15,
          "Opens with a direct answer (first paragraph 15-60 words)",
          "Start with a 1-2 sentence answer to the main question; AI answers favour pages that answer first.")
    if target_query:
        tq = target_query.strip()
        check(_has(tq, p["title"]), f"Target search '{tq}' is in the title", "Put the main words of the search in the title.", 3)
        check(any(_has(tq, h) for h in p["h1"]), "Target search is in the H1", "Use the search's main words in the H1.", 2)
        check(_has(tq, first), "Target search appears in the first 100 words", "Mention it early, naturally.", 2)
        check(_has(tq, urlparse(r["final_url"]).path.replace("-", " ").replace("/", " ")),
              "Target search words are in the address", "Fine to leave for an old page; use them for new pages.")
        check(_has(tq, p["description"]), "Target search is in the meta description", "Include it in the description.")
    score_total = sum(c["_w"] for c in checks)
    score = round(100 * sum(c["_w"] for c in checks if c["ok"]) / score_total) if score_total else 0
    for c in checks:
        c.pop("_w")
    out: dict[str, Any] = {
        "url": norm(r["final_url"]),
        "status": r["status"],
        "score": score,
        "title": p["title"],
        "description": p["description"],
        "h1": p["h1"],
        "outline": [f"{h.upper()}: {t}" for h, t in p["headings"][:30]],
        "words": p["words"],
        "schema": p["schema"],
        "internal_links_out": len(p["internal_links"]),
        "external_links_out": len(p["external_links"]),
        "response_ms": r["ms"],
        "to_fix": [c for c in checks if not c["ok"]],
        "passed": [c["check"] for c in checks if c["ok"]],
    }
    if ranking_queries:
        missing = [q for q in ranking_queries if not _has(q["query"], " ".join([p["title"], *p["h1"],
                                                                                  *[t for _, t in p["headings"]], body_text]))]
        out["searches_this_page_shows_for"] = ranking_queries[:20]
        out["searches_not_covered_on_page"] = missing[:15]
        if missing:
            out["content_tip"] = ("Google already shows this page for the searches in searches_not_covered_on_page, "
                                  "but the page barely mentions them. Add a section or FAQ answer for the biggest ones.")
    return out


# --------------------------------------------------------------------- Core Web Vitals

PSI = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
FIELD = {"LARGEST_CONTENTFUL_PAINT_MS": ("LCP", "ms", 2500), "INTERACTION_TO_NEXT_PAINT": ("INP", "ms", 200),
         "CUMULATIVE_LAYOUT_SHIFT_SCORE": ("CLS", "", 10), "FIRST_CONTENTFUL_PAINT_MS": ("FCP", "ms", 1800),
         "EXPERIMENTAL_TIME_TO_FIRST_BYTE": ("TTFB", "ms", 800)}


def _field(exp: dict[str, Any] | None) -> dict[str, Any] | None:
    if not exp or not exp.get("metrics"):
        return None
    out: dict[str, Any] = {"overall": exp.get("overall_category")}
    for key, (name, unit, good) in FIELD.items():
        m = exp["metrics"].get(key)
        if m:
            v = m.get("percentile")
            shown = round(v / 100, 2) if name == "CLS" else v
            out[name] = {"p75": shown, "unit": unit, "rating": m.get("category"), "good_below": good / 100 if name == "CLS" else good}
    return out


def pagespeed(url: str, strategy: str = "mobile", api_key: str | None = None) -> dict[str, Any]:
    url = check_url(url)
    params = {"url": url, "strategy": strategy, "category": "performance"}
    if api_key:
        params["key"] = api_key
    try:
        r = httpx.get(PSI, params=params, timeout=90)
    except httpx.HTTPError as e:
        raise AdsError(f"PageSpeed Insights didn't answer ({type(e).__name__}). Try again in a minute.") from None
    if r.status_code == 429:
        raise AdsError("PageSpeed Insights' shared quota is used up. Add a PAGESPEED_API_KEY (free) to the server, "
                       "or wait a few minutes.")
    if r.status_code >= 400:
        try:
            msg = (r.json().get("error") or {}).get("message") or r.text[:200]
        except ValueError:
            msg = r.text[:200]
        raise AdsError(f"PageSpeed Insights error ({r.status_code}): {msg}")
    data = r.json()
    lh = data.get("lighthouseResult") or {}
    audits = lh.get("audits") or {}
    opps = []
    for a in audits.values():
        d = a.get("details") or {}
        saving = d.get("overallSavingsMs") or 0
        if d.get("type") == "opportunity" and saving >= 100 and (a.get("score") or 0) < 0.9:
            opps.append({"fix": a.get("title"), "saves_ms": int(saving), "detail": (a.get("displayValue") or "")})
    opps.sort(key=lambda o: o["saves_ms"], reverse=True)
    page_field = _field(data.get("loadingExperience"))
    origin_field = _field(data.get("originLoadingExperience"))
    perf = ((lh.get("categories") or {}).get("performance") or {}).get("score")
    out: dict[str, Any] = {
        "url": url, "strategy": strategy,
        "real_users_this_page": page_field,
        "real_users_whole_site": origin_field,
        "lab_performance_score": round(perf * 100) if perf is not None else None,
        "lab": {k: (audits.get(k) or {}).get("displayValue") for k in
                ("largest-contentful-paint", "total-blocking-time", "cumulative-layout-shift", "speed-index")},
        "top_fixes": opps[:8],
    }
    if not page_field and not origin_field:
        out["note"] = ("Not enough Chrome users for real-world (field) data yet, so only the lab test is shown. "
                       "Google ranks on field data when it exists.")
    else:
        f = page_field or origin_field
        failing = [k for k in ("LCP", "INP", "CLS") if (f.get(k) or {}).get("rating") not in (None, "FAST")]
        out["passes_core_web_vitals"] = not failing
        if failing:
            out["failing"] = failing
    return out
