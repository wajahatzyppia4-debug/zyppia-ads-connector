"""Exact-phrase keyword gaps (Search Console searches vs the words on the page)."""

from app.seo_keywords import KeywordGaps, match
from tests.test_seo import QUERY_PATH, fake_site, gsc_answer, make_seo

PAGE = "https://zwore.pk/bags/tote/"
HTML = ("<html><head><title>Tote Bags in Pakistan | Zwore</title><meta name='description' content='Shop tote bags.'>"
        "</head><body><h1>Tote Bags</h1><h2>What is a tote bag?</h2><p>A tote bag is a large open bag. Tote bags "
        "come in canvas and nylon. Buy tote bags online in Pakistan.</p><img src='a.jpg' alt='green leather tote'>"
        "</body></html>")


def test_match_levels():
    assert match("tote bags online pakistan", "Buy tote bags online in Pakistan") == "variant"
    assert match("tote bag", "A tote bag is") == "exact"
    assert match("tote bag", "Tote bags come") == "variant"
    assert match("canvas tote bag pakistan", HTML) == "scattered"
    assert match("tote bag genero", HTML) == "missing"


def test_page_gaps_rank_and_advise():
    rows = [
        {"query": "zwore", "page": PAGE, "clicks": 1, "impressions": 23, "position": 1.0},
        {"query": "canvas tote bag pakistan", "page": PAGE, "clicks": 0, "impressions": 2, "position": 7.0},
        {"query": "canvas tote bags in pakistan", "page": PAGE, "clicks": 0, "impressions": 1, "position": 12.0},
        {"query": "tote bag genero", "page": PAGE, "clicks": 0, "impressions": 1, "position": 15.0},
        {"query": "what is a tote bag", "page": PAGE, "clicks": 0, "impressions": 1, "position": 9.0},
        {"query": "write for us bags", "page": PAGE, "clicks": 0, "impressions": 1, "position": 45.0},
    ]
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc_answer(rows)})
    kg = KeywordGaps(seo, fake_site({PAGE: (200, HTML)}))
    out = kg.gaps("grt", "dxbtravel.com", PAGE, 90, 1, 30, 5, ["Zwore"], True)
    [page] = out["pages"]
    gaps = {g["query"]: g for g in page["exact_phrase_gaps"]}
    assert "zwore" not in gaps and "write for us bags" not in gaps  # brand, and beyond position 30
    assert list(gaps)[0] == "canvas tote bag pakistan"
    top = gaps["canvas tote bag pakistan"]
    assert top["on_page"] == "scattered" and top["found_in"] == []
    assert top["add_it_to"][0].startswith("Title: lead with 'canvas tote bag pakistan'")
    assert any(t.startswith("FAQ:") for t in gaps["what is a tote bag"]["add_it_to"])
    assert gaps["what is a tote bag"]["on_page"] == "exact" and "headings" in gaps["what is a tote bag"]["found_in"]
    assert "WooCommerce product categories" in out["apply"] and "category description" in out["apply"]


def test_site_wide_picks_pages_with_most_to_gain():
    other = "https://zwore.pk/shoes/"
    rows = [
        {"query": "canvas tote bag pakistan", "page": PAGE, "clicks": 0, "impressions": 50, "position": 7.0},
        {"query": "loafers", "page": other, "clicks": 9, "impressions": 10, "position": 2.0},
    ]
    seo, _ = make_seo({("gsc", "POST", QUERY_PATH): gsc_answer(rows)})
    kg = KeywordGaps(seo, fake_site({PAGE: (200, HTML), other: (200, "<title>Loafers</title><p>loafers</p>")}))
    out = kg.gaps("grt", "dxbtravel.com", None, 90, 1, 30, 1, [], False)
    assert [p["page"] for p in out["pages"]] == [PAGE]
