"""Conversion labels: repeated API fields survive row_to_dict, calls-from-website tags, call reporting."""

import pytest

from app.ads import AdsError, row_to_dict
from app.writes import send_to_ids
from tests.test_phase4 import ACCT, CONV_ROW, TRACKING, U, setup_env

CALL_SNIPPET = [{"type_": "WEBPAGE", "page_format": "HTML", "event_snippet": "",
                 "global_site_tag": "gtag('config', 'AW-987654321/CaLL_9', {'phone_conversion_number': '(08) 1'});"}]
CALL_ROW = {**CONV_ROW, "conversion_action.id": 55, "conversion_action.name": "Calls from website",
            "conversion_action.type": "WEBSITE_CALL", "conversion_action.category": "PHONE_CALL_LEAD",
            "conversion_action.tag_snippets": CALL_SNIPPET}


def test_repeated_fields_are_kept_in_rows():
    from google.ads.googleads.v26.common.types.tag_snippet import TagSnippet
    from google.ads.googleads.v26.services.types.google_ads_service import GoogleAdsRow
    r = GoogleAdsRow()
    r.conversion_action.tag_snippets.append(TagSnippet(
        event_snippet="gtag('event', 'conversion', {'send_to': 'AW-17913944696/aBc_1-2'});"))
    r.ad_group_ad.ad.final_urls.append("https://site.test")
    d = row_to_dict(r, ["conversion_action.tag_snippets", "ad_group_ad.ad.final_urls"])
    assert d["ad_group_ad.ad.final_urls"] == ["https://site.test"]
    assert send_to_ids(d["conversion_action.tag_snippets"]) == {"conversion_id": "17913944696",
                                                                "conversion_label": "aBc_1-2"}


def test_label_found_in_global_site_tag_for_website_calls():
    assert send_to_ids(CALL_SNIPPET) == {"conversion_id": "987654321", "conversion_label": "CaLL_9"}


def test_list_shows_tag_kind_and_missing_label_problem():
    no_tag = {**CONV_ROW, "conversion_action.id": 66, "conversion_action.name": "Old", "conversion_action.tag_snippets": []}
    _, _, _, conv, _ = setup_env([("segments.date", []), ("FROM conversion_action", [CALL_ROW, no_tag]), TRACKING])
    items = {i["name"]: i for i in conv.list("grt", ACCT, False)["conversion_actions"]}
    assert items["Calls from website"]["gtm"]["tag_kind"] == "calls_from_website"
    assert any("no tag code" in p for p in items["Old"]["problems"])


def test_setup_existing_website_call_makes_awcc_tag_on_all_pages():
    from app.gtm import ALL_PAGES
    w, _, _, _, g = setup_env([("FROM conversion_action", [CALL_ROW]), TRACKING])
    with pytest.raises(AdsError, match="phone_number"):
        g.setup("grt", U, "3993556480", {"container": "GTM-TEST", "conversion_action_id": "55"})
    ch = g.setup("grt", U, "3993556480", {"container": "GTM-TEST", "conversion_action_id": "55",
                                          "phone_number": "(08) 6261 5940"})
    tag = next(s["b"] for s in ch.gtm if s["k"] == "tag" and s["b"]["type"] == "awcc")
    params = {p["key"]: p["value"] for p in tag["parameter"]}
    assert params == {"conversionId": "987654321", "conversionLabel": "CaLL_9", "phoneNumber": "(08) 6261 5940"}
    assert tag["firingTriggerId"] == [ALL_PAGES]
    assert not any(s["k"] == "trigger" for s in ch.gtm)
    assert any("Call reporting is off" in x for x in ch.warnings)
    done = w.apply(U, "grt", w.preview(U, "grt", ch)["confirm_token"], True)
    assert done["status"] == "done"


def test_call_reporting_change_and_undo():
    tracking = ("FROM customer", [{**TRACKING[1][0], "customer.call_reporting_setting.call_reporting_enabled": False}])
    _, _, _, conv, _ = setup_env([tracking])
    ch = conv.call_reporting("grt", ACCT, True, None)
    op = ch.ops[0].customer_operation
    assert op.update.call_reporting_setting.call_reporting_enabled
    assert set(op.update_mask.paths) == {"call_reporting_setting.call_reporting_enabled",
                                         "call_reporting_setting.call_conversion_reporting_enabled"}
    assert "off -> on" in ch.lines[0]
