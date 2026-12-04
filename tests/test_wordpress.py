"""Zyppia SEO phase 2: WordPress changes (preview -> apply -> undo), the helper plugin, and content tools."""

import hashlib
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from app import seo_crawl
from app.ads import AdsError
from app.config import wp_sites
from app.seo_content import SeoContent, cluster, intent
from app.wordpress import WordPress, apply_edits, find_linkable, unique_window
from tests.test_seo import NOW, QUERY_PATH, fake_site, gsc_answer, html, make_seo
from tests.test_writes import make

ROOT = Path(__file__).resolve().parent.parent
U = "w@z.test"
PAGE_HTML = ("<!-- wp:paragraph --><p>Our evening desert safari picks you up from your hotel. Many guests add a "
             "dhow cruise in Dubai Marina the next night.</p><!-- /wp:paragraph -->"
             "<h2>Why book a desert safari</h2><p>See the <a href=\"/dunes/\">dunes</a> at sunset.</p>")


# ------------------------------------------------------------------ the plugin


@pytest.mark.skipif(not shutil.which("php"), reason="php not installed")
@pytest.mark.parametrize("engine,title_key", [("yoast", "_yoast_wpseo_title"), ("rankmath", "rank_math_title"),
                                              ("none", "_zyppia_title")])
def test_helper_plugin_routes(engine, title_key):
    out = subprocess.run(["php", str(ROOT / "tests/php/run_helper.php"), engine], capture_output=True, text=True,
                         check=True).stdout
    r = json.loads(out)
    assert r["status"]["seo_engine"] == engine and r["resolve"]["id"] == 7
    assert r["resolve"]["content_md5"] == hashlib.md5(b"<p>Book a desert safari today.</p>").hexdigest()
    assert r["resolve_missing"] == {"error": "zyppia_not_found", "status": 404}
    assert r["seo_set"]["previous"]["seo_title"] == "" and r["seo_read"]["noindex"] is True
    assert r["seo_after_undo"] == {"seo_title": "", "meta_description": "", "focus_keyword": "", "canonical": "",
                                   "noindex": False, "schema": ""}
    assert title_key not in r["raw_meta"]  # undo removed it again
    assert r["content_conflict"] == {"error": "zyppia_changed", "status": 409}
    assert r["content_now"] == "<p>New text.</p>" and r["content_restored"] == "<p>Book a desert safari today.</p>"
    assert r["restore_missing"]["status"] == 404 and r["no_rights"] == "forbidden"


def test_plugin_zip_matches_source():
    with zipfile.ZipFile(ROOT / "wordpress/zyppia-seo-helper.zip") as z:
        packed = z.read("zyppia-seo-helper/zyppia-seo-helper.php")
    assert packed == (ROOT / "wordpress/zyppia-seo-helper/zyppia-seo-helper.php").read_bytes(), \
        "Rebuild wordpress/zyppia-seo-helper.zip after changing the plugin"


def test_wp_sites_setting():
    sites = wp_sites("# comment\nhttps://www.DXBtravel.com/ editor abcd efgh ijkl\n\nhttps://b.com u p")
    assert sites == {"dxbtravel.com": ("https://www.DXBtravel.com", "editor", "abcd efgh ijkl"),
                     "b.com": ("https://b.com", "u", "p")}
    with pytest.raises(RuntimeError, match="line 1"):
        wp_sites("http://insecure.com u p")


# ------------------------------------------------------------------ a fake WordPress site


class FakeSite:
    def __init__(self, content=PAGE_HTML):
        self.posts = {7: {"id": 7, "type": "page", "rest_base": "pages", "status": "publish", "title": "Desert Safari",
                          "link": "https://dxbtravel.com/desert-safari/", "content": content, "builder": None,
                          "block_editor": True, "seo_engine": "yoast",
                          "seo": {"seo_title": "Desert Safari", "meta_description": "", "focus_keyword": "",
                                  "canonical": "", "noindex": False, "schema": ""}}}
        self.backups, self.calls, self.next_id = {}, [], 100

    def __call__(self, host, method, path, params=None, body=None):
        self.calls.append((method, path, params, body))
        if path == "zyppia-seo/v1/status":
            return {"helper_version": "1.0.0", "seo_engine": "yoast", "can_publish": True}
        if path == "zyppia-seo/v1/resolve":
            pid = params.get("id") or (7 if "desert-safari" in (params.get("url") or "") else 0)
            if pid not in self.posts:
                raise AdsError("not a post")
            p = dict(self.posts[pid])
            p["content_md5"] = hashlib.md5(p["content"].encode()).hexdigest()
            if not params.get("content"):
                p.pop("content")
            return p
        if path == "zyppia-seo/v1/seo":
            p = self.posts[int(body["id"])]
            fields = {k: v for k, v in body.items() if k != "id"}
            prev = {k: p["seo"].get(k, "") for k in fields}
            p["seo"].update(fields)
            return {"id": p["id"], "previous": prev}
        if path == "zyppia-seo/v1/content":
            p = self.posts[body["id"]]
            if hashlib.md5(p["content"].encode()).hexdigest() != body["expect_md5"]:
                raise AdsError("The page was edited since the preview. Preview the change again.")
            key = f"k{len(self.backups)}"
            self.backups[key] = p["content"]
            p["content"] = body["content"]
            return {"id": p["id"], "backup_key": key}
        if path == "zyppia-seo/v1/restore":
            self.posts[body["id"]]["content"] = self.backups[body["backup_key"]]
            return {"id": body["id"]}
        if method == "POST" and path in ("wp/v2/posts", "wp/v2/pages"):
            self.next_id += 1
            self.posts[self.next_id] = {"id": self.next_id, "type": "post", "title": body["title"],
                                        "status": body["status"], "content": body["content"],
                                        "seo": {"seo_title": "", "meta_description": "", "focus_keyword": ""}}
            return {"id": self.next_id}
        if method == "DELETE":
            self.posts[int(path.rsplit("/", 1)[1])]["status"] = "trash"
            return {"id": int(path.rsplit("/", 1)[1])}
        raise AssertionError(f"unexpected {method} {path}")


def setup(content=PAGE_HTML):
    w, _ = make()
    wp = WordPress(type("S", (), {"wp_sites": {"dxbtravel.com": ("https://dxbtravel.com", "editor", "pw")}})())
    site = FakeSite(content)
    wp.call = site
    w.wp = wp
    return w, wp, site


def run(w, ch):
    prev = w.preview(U, "grt", ch)
    return prev, w.apply(U, "grt", prev["confirm_token"], confirm_large_change=bool(prev["needs_extra_confirmation"]))


def undo(w, token):
    prev = w.undo_preview(U, "grt", token)
    return w.apply(U, "grt", prev["confirm_token"], confirm_large_change=bool(prev["needs_extra_confirmation"]))


# ------------------------------------------------------------------ changes


def test_seo_fields_preview_apply_undo():
    w, wp, site = setup()
    prev, done = run(w, wp.seo_change("https://dxbtravel.com/desert-safari/",
                                      {"seo_title": "Desert Safari Dubai | From AED 99", "meta_description": "Book now."}))
    assert "WordPress has no test mode" in prev["status"]
    assert "SEO title: 'Desert Safari' -> 'Desert Safari Dubai | From AED 99'" in prev["details"]
    assert site.posts[7]["seo"]["seo_title"] == "Desert Safari Dubai | From AED 99"
    undo(w, done["undo_token"])
    assert site.posts[7]["seo"]["seo_title"] == "Desert Safari" and site.posts[7]["seo"]["meta_description"] == ""


def test_noindex_needs_extra_confirmation_and_unknown_site_is_refused():
    w, wp, _ = setup()
    prev = w.preview(U, "grt", wp.seo_change("https://dxbtravel.com/desert-safari/", {"noindex": True}))
    assert prev["needs_extra_confirmation"]
    with pytest.raises(AdsError, match="extra confirmation"):
        w.apply(U, "grt", prev["confirm_token"], confirm_large_change=False)
    with pytest.raises(AdsError, match="isn't a connected WordPress site"):
        wp.seo_change("https://other.com/x/", {"seo_title": "x"})
    with pytest.raises(AdsError, match="60"):
        wp.seo_change("https://dxbtravel.com/desert-safari/", {"seo_title": "x" * 80})


def test_content_edit_is_checked_again_at_apply_and_undone_from_backup():
    w, wp, site = setup()
    ch = wp.edit_change("https://dxbtravel.com/desert-safari/", [{"find": "picks you up", "replace": "collects you"}],
                        None, "<h2>FAQs</h2><p>How long is it? Six hours.</p>")
    prev = w.preview(U, "grt", ch)
    site.posts[7]["content"] += " edited by hand"  # someone edits the page between preview and yes
    with pytest.raises(AdsError, match="edited since the preview"):
        w.apply(U, "grt", prev["confirm_token"], False)
    site.posts[7]["content"] = PAGE_HTML
    _, done = run(w, wp.edit_change("https://dxbtravel.com/desert-safari/",
                                    [{"find": "picks you up", "replace": "collects you"}], None, "<h2>FAQs</h2>"))
    assert "collects you" in site.posts[7]["content"] and site.posts[7]["content"].endswith("<h2>FAQs</h2>")
    undo(w, done["undo_token"])
    assert site.posts[7]["content"] == PAGE_HTML
    with pytest.raises(AdsError, match="2 times"):
        wp.edit_change("https://dxbtravel.com/desert-safari/", [{"find": "desert safari", "replace": "x"}], None, None)


def test_internal_links_go_in_plain_text_only():
    w, wp, site = setup()
    links = [{"anchor_text": "dhow cruise", "target_url": "https://dxbtravel.com/dhow/"},
             {"anchor_text": "desert safari", "target_url": "https://dxbtravel.com/safari-prices/"},
             {"anchor_text": "dunes", "target_url": "https://dxbtravel.com/sand/"},
             {"anchor_text": "camel", "target_url": "https://dxbtravel.com/camel/"}]
    prev, done = run(w, wp.links_change("https://dxbtravel.com/desert-safari/", links))
    c = site.posts[7]["content"]
    assert '<a href="https://dxbtravel.com/dhow/">dhow cruise</a> in Dubai Marina' in c
    assert 'evening <a href="https://dxbtravel.com/safari-prices/">desert safari</a> picks' in c
    assert "<h2>Why book a desert safari</h2>" in c  # never inside a heading
    assert any("dunes" in s and "camel" in s for s in prev["warnings"])  # already a link / not found
    undo(w, done["undo_token"])
    assert site.posts[7]["content"] == PAGE_HTML


def test_draft_is_created_as_draft_with_seo_and_undo_bins_it():
    w, wp, site = setup()
    body = "<p>" + "word " * 700 + "</p><h2>Prices</h2>"
    prev, done = run(w, wp.draft_change("dxbtravel.com", "Desert Safari Prices 2027", body, "post",
                                        "Desert Safari Prices", {"seo_title": "Desert Safari Prices 2027",
                                                                 "meta_description": "All prices."}))
    new = site.posts[101]
    assert new["status"] == "draft" and new["seo"]["seo_title"] == "Desert Safari Prices 2027"
    assert ("POST", "wp/v2/posts") in [(m, p) for m, p, _, _ in site.calls]
    assert any("draft" in x for x in prev["warnings"])
    undo(w, done["undo_token"])
    assert new["status"] == "trash"


def test_schema_change_wraps_lists():
    w, wp, site = setup()
    run(w, wp.schema_change("https://dxbtravel.com/desert-safari/",
                            [{"@type": "FAQPage", "mainEntity": []}, {"@type": "Service", "name": "Safari"}]))
    s = json.loads(site.posts[7]["seo"]["schema"])
    assert s["@context"] == "https://schema.org" and [g["@type"] for g in s["@graph"]] == ["FAQPage", "Service"]
    with pytest.raises(AdsError, match="@type"):
        wp.schema_change("https://dxbtravel.com/desert-safari/", {"name": "no type"})


def test_text_helpers():
    t = '<p>Book a <a href="/x">desert safari</a> or a desert safari tour.</p><h2>desert safari</h2>'
    s, e = find_linkable(t, "desert safari")
    assert t[s - 4:e] == "a a desert safari"[-17:] or t[s:e] == "desert safari"
    assert t[:s].endswith("or a ")
    win = unique_window(t, s, e)
    assert t.count(win) == 1
    assert apply_edits("abc", [{"find": "b", "replace": "B"}], "<p>start</p>", None) == "<p>start</p>\n\naBc"
    assert find_linkable('<img alt="desert safari">', "desert safari") is None


# ------------------------------------------------------------------ content tools


def test_content_gaps_and_brief():
    rows = NOW + [
        {"query": "how long is desert safari dubai", "page": "https://dxbtravel.com/", "clicks": 0, "impressions": 300, "position": 24.0},
        {"query": "desert safari dubai how long", "page": "https://dxbtravel.com/", "clicks": 0, "impressions": 120, "position": 26.0},
        {"query": "hatta day trip price", "page": "https://dxbtravel.com/", "clicks": 1, "impressions": 200, "position": 18.0},
    ]
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc_answer(rows)})
    sc = SeoContent(seo, lambda: set())
    g = sc.gaps("grt", "dxbtravel.com", 90, 30, 10)
    top = g["ideas"][0]
    assert top["impressions"] == 420 and top["do"].startswith("create a new guide")
    assert set(top["searches"]) == {"how long is desert safari dubai", "desert safari dubai how long"}
    b = sc.brief("grt", "dxbtravel.com", "desert safari dubai", 90)
    assert b["recommendation"].startswith("Improve the existing page https://dxbtravel.com/safari/")
    assert "how long is desert safari dubai" in b["questions_people_ask"]
    assert any(o.startswith("H2: How long is desert safari dubai") for o in b["suggested_outline"])


def test_internal_link_suggestions(monkeypatch):
    pages = {
        "https://dxbtravel.com/": (200, html("DXB Travel tours and safaris in Dubai", links=["/safari/", "/blog/"])),
        "https://dxbtravel.com/blog/": (200, "<html><head><title>Blog about Dubai trips</title></head><body><h1>Blog</h1>"
                                             "<p>Our guide to the best desert safari dubai has to offer this winter.</p>"
                                             "</body></html>"),
        "https://dxbtravel.com/safari/": (200, html("Desert Safari Dubai | DXB Travel", h1="Desert Safari Dubai", links=["/"])),
    }
    monkeypatch.setattr(seo_crawl, "safe_fetch", fake_site(pages))
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc_answer(NOW)})
    sc = SeoContent(seo, lambda: {"dxbtravel.com"})
    out = sc.link_suggestions("grt", "dxbtravel.com", "https://dxbtravel.com/safari/", 10, 1)
    s = out["targets"][0]["suggestions"]
    assert s[0]["from_page"] == "https://dxbtravel.com/blog/" and s[0]["anchor_text"] == "desert safari dubai"
    assert s[0]["apply_with"] == "wp_add_internal_links"
    assert all(x["from_page"] != "https://dxbtravel.com/" for x in s)  # already links there


def test_ai_readiness(monkeypatch):
    home = "https://dxbtravel.com/"
    page = ('<html><head><title>DXB Travel desert safari and city tours</title><meta name="viewport" content="x">'
            '<script type="application/ld+json">{"@type":"TravelAgency","sameAs":["https://facebook.com/dxb"]}</script>'
            '<meta property="article:published_time" content="2026-01-01"></head><body><h1>DXB Travel</h1>'
            '<p>DXB Travel runs desert safaris and city tours in Dubai with hotel pickup and English-speaking guides every day.</p>'
            '<h2>How long is a desert safari?</h2><p>' + "word " * 600 + '</p></body></html>')
    monkeypatch.setattr(seo_crawl, "safe_fetch", fake_site({
        home: (200, page),
        "https://dxbtravel.com/robots.txt": (200, "User-agent: OAI-SearchBot\nDisallow: /\nUser-agent: GPTBot\nDisallow: /\n"),
    }))
    seo, _ = make_seo({})
    out = SeoContent(seo, lambda: set()).ai_readiness(home, 5)
    first = [f["check"] for f in out["fix_first"]]
    assert first[0].startswith("robots.txt lets OAI-SearchBot in")
    assert "Pages open with a direct answer" in out["passed"]
    assert any(p.startswith("Home page says who the business is") for p in out["passed"])
    assert out["ai_training_bots"]["allowed"]["GPTBot"] is False
    assert 0 < out["score"] < 100


def test_cluster_and_intent():
    groups = cluster([{"query": "desert safari price", "impressions": 50}, {"query": "price of desert safari", "impressions": 40},
                      {"query": "burj khalifa tickets", "impressions": 30}])
    assert [len(g) for g in groups] == [2, 1]
    assert intent(["how long is a safari"]).startswith("guide") and intent(["safari price"]).startswith("service page with")
