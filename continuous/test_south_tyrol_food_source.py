import copy
import io
import json
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from south_tyrol_food_source import API, FOOD_TAGS, LICENCE, south_tyrol_food_leads


def listing(identifier="smgpoi001be88b8d5955be1e689d0ca9b5a4aa"):
    return {
        "Id": identifier, "Active": True, "Source": "lts", "Shortname": ".",
        "LicenseInfo": {"License": "CC0", "ClosedData": False, "LicenseHolder": "https://www.lts.it"},
        "ODHTags": [{"Id": "gastronomy"}, {"Id": "pizzerias"}],
        "Detail": {"en": {"Title": "Market Pizzeria"}},
        "ContactInfos": {"en": {
            "CompanyName": "Market Pizzeria", "Url": "https://market.example.org/menu?ref=listing",
            "City": "La Villa", "CountryCode": None, "CountryName": "Italy",
            "Email": "someone@example.org", "Phonenumber": "+390000000",
        }},
    }


def page(*items, number=1, total=1):
    return {"Items": list(items), "TotalPages": total, "CurrentPage": number}


class SouthTyrolFoodTests(unittest.TestCase):
    def test_uses_restaurant_site_exact_record_and_licence_without_contact_enrollment(self):
        row = listing()
        leads, cursor, done = south_tyrol_food_leads("", lambda _: page(row))
        self.assertEqual((cursor, done), ("", True))
        self.assertEqual(len(leads), 1)
        lead = leads[0]
        self.assertEqual(lead["business_name"], "Market Pizzeria")
        self.assertEqual(lead["website"], "https://market.example.org/menu")
        self.assertEqual((lead["city"], lead["region"], lead["country"]), ("La Villa", "South Tyrol", "IT"))
        self.assertEqual(lead["source_ref"], API + "/" + row["Id"])
        self.assertEqual(lead["signals"]["source_license"], LICENCE)
        self.assertIn("LTS", lead["signals"]["source_attribution"])
        self.assertEqual(lead["signals"]["source_food_tags"], ["pizzerias"])
        self.assertNotIn("email", lead)
        self.assertNotIn("phone", lead)
        self.assertNotIn("someone@example.org", json.dumps(lead))

    def test_excludes_wineries_inactive_closed_data_and_unknown_licences(self):
        variants = []
        for field, value in (
            ("ODHTags", [{"Id": "gastronomy"}, {"Id": "weinkellereien"}]),
            ("ODHTags", [{"Id": "Restaurants"}]), ("Active", False), ("Active", "true"),
            ("Source", "another-provider"), ("Id", "../secret"),
            ("LicenseInfo", {"License": "CC0", "ClosedData": True}),
            ("LicenseInfo", {"License": "CC0"}),
            ("LicenseInfo", {"License": "unknown", "ClosedData": False}),
        ):
            variants.append({**listing(), field: value})
        leads, _, _ = south_tyrol_food_leads("", lambda _: page(*variants, listing()))
        self.assertEqual(len(leads), 1)

    def test_requires_business_site_and_explicit_italy_with_locale_fallback(self):
        variants = []
        for url in ("https://facebook.com/example", "https://www.booking.com/example",
                    "https://suedtirol.info/place", "http://127.0.0.1/", "https://internal.local/", ""):
            item = listing()
            item["ContactInfos"]["en"]["Url"] = url
            variants.append(item)
        for code, name in (("AT", "Italy"), (None, ""), (None, "Austria")):
            item = listing()
            item["ContactInfos"]["en"].update(CountryCode=code, CountryName=name)
            variants.append(item)
        fallback = listing()
        fallback["ContactInfos"]["it"] = copy.deepcopy(fallback["ContactInfos"]["en"])
        fallback["ContactInfos"]["it"].update(CountryCode="IT", CountryName="Italia")
        fallback["ContactInfos"]["en"]["CountryName"] = ""
        fallback["Detail"] = {"it": {"Title": "Pizzeria del Mercato"}}
        leads, _, _ = south_tyrol_food_leads("", lambda _: page(*variants, fallback))
        self.assertEqual([lead["business_name"] for lead in leads], ["Pizzeria del Mercato"])

    def test_resume_and_completion_follow_upstream_pages_even_if_rows_filtered(self):
        first = listing()
        first["ODHTags"] = [{"Id": "gastronomy"}]
        fetch = Mock(side_effect=[page(first, total=2), page(listing(), number=2, total=2)])
        leads, cursor, done = south_tyrol_food_leads("", fetch)
        self.assertEqual((leads, cursor, done), ([], "2", False))
        leads, cursor, done = south_tyrol_food_leads(cursor, fetch)
        self.assertEqual((len(leads), cursor, done), (1, "", True))
        self.assertEqual([call.args for call in fetch.call_args_list], [(1,), (2,)])

    def test_invalid_cursor_and_incomplete_responses_raise_without_advancing(self):
        fetch = Mock()
        for cursor in (None, 1, "0", "-1", "01", "1000000", "../2"):
            with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                south_tyrol_food_leads(cursor, fetch)
        fetch.assert_not_called()
        for result in (None, {}, page(number=2), page(total=2), page(listing(), total=0),
                       page(listing(), total=True), page(*([listing()] * 101)), page("invalid")):
            with self.subTest(result=result), self.assertRaises(ValueError):
                south_tyrol_food_leads("", lambda _: result)

    @staticmethod
    def response(body, url=API):
        response = io.BytesIO(body)
        response.geturl = lambda: url
        return response

    def test_live_request_is_a_bounded_get_with_narrow_tags_and_stable_sort(self):
        with patch("south_tyrol_food_source.urlopen", return_value=self.response(json.dumps(page(listing())).encode())) as fetch:
            leads, _, _ = south_tyrol_food_leads("")
        self.assertEqual(len(leads), 1)
        request = fetch.call_args.args[0]
        query = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(query["tagfilter"], [",".join(FOOD_TAGS)])
        self.assertEqual(query["pagesize"], ["100"])
        self.assertEqual(query["rawsort"], ["Id"])
        self.assertEqual(query["active"], ["true"])
        with patch("south_tyrol_food_source.MAX_RESPONSE", 10), patch(
            "south_tyrol_food_source.urlopen", return_value=self.response(b"01234567890")
        ), self.assertRaisesRegex(ValueError, "size limit"):
            south_tyrol_food_leads("")
        with patch("south_tyrol_food_source.urlopen", return_value=self.response(b"{}", "https://example.org")), self.assertRaisesRegex(ValueError, "response host"):
            south_tyrol_food_leads("")


if __name__ == "__main__":
    unittest.main()
