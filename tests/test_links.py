"""Zyppia SEO phase 3: backlink opportunities from free data (search + our own page checks)."""

import httpx
import pytest

from app import seo_crawl
from app.ads import AdsError
from app.seo_links import Links, Search, contacts, domain, is_platform
from tests.test_seo import fake_site

SITE = "zwore.pk"


def brave(results_by_query):
    calls = []

    def http(method, url, params=None, headers=None, timeout=None):
        calls.append(dict(params))
        assert headers["X-Subscription-Token"] == "key"
        if params.get("country") == "ZZ":
            return httpx.Response(422, json={})
        rows = results_by_query.get(params["q"], [])
        return httpx.Response(200, json={"web": {"results": [
            {"url": u, "title": t, "description": f"<strong>{t}</strong> snippet"} for u, t in rows]}})

    return Search("key", http), calls


def page(title, body="", links=(), extra=""):
    a = "".join(f'<a href="{h}">{t}</a>' for h, t in links)
    return f"<html><head><title>{title}</title>{extra}</head><body><h1>{title}</h1><p>{body}</p>{a}</body></html>"


def test_helpers():
    assert domain("https://www.Zwore.pk/x") == "zwore.pk" and domain("zwore.pk") == "zwore.pk"
    assert is_platform("m.facebook.com") and not is_platform("shoeblog.pk")
    c = contacts('<a href="mailto:editor@shoeblog.pk">mail</a> img@2x.png hello@example.com '
                 '<a href="/contact-us/">Contact</a><a href="/shop/">Shop</a>', "https://shoeblog.pk/post/")
    assert c == {"emails": ["editor@shoeblog.pk"], "contact_pages": ["https://shoeblog.pk/contact-us/"]}


def test_without_a_key_search_tools_explain_and_free_sources_still_work():
    links = Links(Search(None))
    with pytest.raises(AdsError, match="Brave Search API"):
        links.prospects(SITE, ["shoes"], ["resource_page"], "PK", "", 10, 0, [])
    out = links.free_sources(SITE, "shoe store", "PK", "Pakistan")
    assert out["start_here"][0]["name"] == "Google Business Profile" and "Brave" in out["note"]


def test_unsupported_country_searches_everywhere():
    search, calls = brave({"x": [("https://a.com/", "A")]})
    assert search("x", "zz") == [{"url": "https://a.com/", "title": "A", "snippet": "A snippet"}]
    assert calls[0]["country"] == "ZZ" and "country" not in calls[1]


def test_prospects_are_ranked_checked_and_filtered():
    search, calls = brave({
        'leather shoes "useful links"': [("https://shoeblog.pk/resources/", "Shoe resources"),
                                          ("https://www.facebook.com/shoes", "FB"),
                                          ("https://zwore.pk/blog/", "Own site"),
                                          ("https://gone.pk/links/", "Gone")],
        'leather shoes "write for us"': [("https://fashionmag.pk/write-for-us/", "Write for us"),
                                          ("https://shoeblog.pk/guest/", "Guest")],
        'leather shoes intitle:resources': [("https://linker.pk/list/", "Already links")],
    })
    fetch = fake_site({
        "https://shoeblog.pk/resources/": (200, page("Shoe resources", links=[("mailto:ed@shoeblog.pk", "mail"),
                                                                               ("/contact/", "Contact")])),
        "https://fashionmag.pk/write-for-us/": (200, page("Write for us", links=[("https://other.com/", "x")])),
        "https://linker.pk/list/": (200, page("Already links", links=[("https://www.zwore.pk/", "Zwore")])),
    })
    links = Links(search, fetch)
    out = links.prospects(SITE, ["leather shoes"], ["resource_page", "guest_post"], "PK", "", 10, 10, ["comp.pk"])
    doms = [p["domain"] for p in out["prospects"]]
    assert doms[0] == "shoeblog.pk"  # found twice, resource page
    assert "facebook.com" not in doms and SITE not in doms and "linker.pk" not in doms
    assert out["already_link_to_you"] == ["linker.pk"] and out["dead_or_blocked"] == ["https://gone.pk/links/"]
    top = out["prospects"][0]
    assert top["check"]["emails"] == ["ed@shoeblog.pk"] and top["check"]["contact_pages"] == ["https://shoeblog.pk/contact/"]
    assert out["searches_used"] == len(calls) == 6
    assert all(c["country"] == "PK" for c in calls)


def test_unlinked_mentions_confirms_on_the_page():
    search, _ = brave({'"Zwore" -site:zwore.pk': [("https://news.pk/best-brands/", "Best brands"),
                                                   ("https://blog.pk/review/", "Review"),
                                                   ("https://nope.pk/", "Not really")]})
    fetch = fake_site({
        "https://news.pk/best-brands/": (200, page("Best brands", "Local label Zwore makes great loafers.")),
        "https://blog.pk/review/": (200, page("Review", "We tried Zwore.", links=[("https://zwore.pk/", "Zwore")])),
        "https://nope.pk/": (200, page("Other", "Nothing here.")),
    })
    out = Links(search, fetch).unlinked_mentions(SITE, ["Zwore"], None, 20)
    assert [r["url"] for r in out["unlinked_mentions"]] == ["https://news.pk/best-brands/"]
    assert "zwore makes great loafers" in out["unlinked_mentions"][0]["mention"]
    assert out["already_linked"] == ["https://blog.pk/review/"]


def test_broken_links_match_a_replacement(monkeypatch):
    fetch = fake_site({
        "https://shoeblog.pk/resources/": (200, page("Resources", links=[
            ("https://deadshoes.com/leather-care-guide/", "leather care guide"),
            ("https://alive.com/", "alive"), ("https://zwore.pk/", "us"), ("https://twitter.com/x", "tw")])),
    })
    monkeypatch.setattr(seo_crawl, "crawl", lambda home, n, keep_pages=False: {"_pages": {
        "https://zwore.pk/blog/leather-care/": {"status": 200, "title": "How to care for leather shoes", "h1": []},
        "https://zwore.pk/sale/": {"status": 200, "title": "Sale", "h1": []}}})
    status = {"https://deadshoes.com/leather-care-guide/": 404, "https://alive.com/": 200}
    out = Links(Search(None), fetch).broken_links(SITE, [], ["https://shoeblog.pk/resources/"], None, 5, 50,
                                                   status=lambda u: status[u])
    assert out["links_checked"] == 2  # own site and social links aren't checked
    [b] = out["broken_links"]
    assert b["dead_link"] == "https://deadshoes.com/leather-care-guide/" and b["status"] == 404
    assert b["your_replacement"] == "https://zwore.pk/blog/leather-care/"


def test_outreach_draft_and_link_check():
    fetch = fake_site({
        "https://shoeblog.pk/resources/": (200, page("Shoe resources", links=[("mailto:ed@shoeblog.pk", "m")],
                                                     extra='<meta name="author" content="Sara Khan">')),
        "https://news.pk/a/": (200, page("A", links=[("https://zwore.pk/shoes/", "Zwore shoes")])),
    })
    links = Links(Search(None), fetch)
    d = links.outreach("https://shoeblog.pk/resources/", SITE, "broken", "https://zwore.pk/blog/care/",
                       "https://dead.com/x", "Ali, Zwore")
    assert d["to"] == ["ed@shoeblog.pk"] and d["body"].startswith("Hi Sara,")
    assert "https://dead.com/x" in d["body"] and "https://zwore.pk/blog/care/" in d["body"] and "Ali, Zwore" in d["body"]
    with pytest.raises(AdsError, match="didn't open"):
        links.outreach("https://missing.pk/", SITE, "mention", None, None, None)
    chk = links.link_check(SITE, ["https://news.pk/a/", "https://shoeblog.pk/resources/", "https://missing.pk/"])
    assert chk["linking"] == 1 and chk["pages"][0]["link"]["anchor"] == "Zwore shoes"
    assert chk["pages"][2]["live"] is False
