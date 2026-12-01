import io
import json
import unittest
import zipfile
from unittest.mock import patch

import taiwan_food_source as source


def item(number=1, **changes):
    return {"RestaurantID": f"Restaurant_C_000_{number:06}", "RestaurantName": "Example restaurant",
            "WebsiteURL": "https://restaurant.example.org", "PostalAddress": {"City": "Taipei", "Town": "District"},
            "Telephones": [{"Tel": "+886-2-12345678"}], "ServiceStatus": 1, **changes}


class TaiwanFoodTests(unittest.TestCase):
    def test_archive_uses_restaurant_schema_and_member_not_hotel_data(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as stream:
            stream.writestr("RestaurantList.json", json.dumps({"Restaurants": [item()]}))
        self.assertEqual(source._read_archive(archive.getvalue())[0]["RestaurantID"], item()["RestaurantID"])
        wrong = io.BytesIO()
        with zipfile.ZipFile(wrong, "w") as stream:
            stream.writestr("HotelList.json", json.dumps({"Hotels": [item()]}))
        with self.assertRaises(ValueError):
            source._read_archive(wrong.getvalue())

    def test_stable_cursor_survives_reordering_and_duplicate_rows(self):
        records = [item(3), item(1), item(2), item(2)]
        with patch.object(source, "PAGE_SIZE", 2):
            rows, cursor, done = source.taiwan_food_leads("", lambda: records)
            self.assertEqual(len(rows), 2)
            self.assertFalse(done)
            self.assertEqual(cursor, item(2)["RestaurantID"])
            tail, after, finished = source.taiwan_food_leads(cursor, lambda: list(reversed(records)))
        self.assertEqual(len(tail), 1)
        self.assertEqual(tail[0]["signals"]["source_record_id"], item(3)["RestaurantID"])
        self.assertTrue(finished)
        self.assertEqual(after, "")

    def test_status_two_is_outside_hours_and_zero_is_permanently_closed(self):
        records = [item(1, ServiceStatus=0), item(2, ServiceStatus=2), item(3, ServiceStatus=3)]
        rows, _, _ = source.taiwan_food_leads("", lambda: records)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["signals"]["source_business_status"], "outside_operating_hours")
        self.assertEqual(rows[1]["signals"]["source_business_status"], "temporarily_closed")

    def test_social_profiles_missing_website_and_other_ids_are_not_business_sites(self):
        rows, _, _ = source.taiwan_food_leads("", lambda: [item(1, WebsiteURL="https://facebook.com/cafe"), item(2, WebsiteURL="")])
        self.assertEqual(rows, [])
        with self.assertRaises(ValueError):
            source.taiwan_food_leads("", lambda: [item(RestaurantID="Hotel_123")])

    def test_directory_listing_queries_never_become_a_shared_restaurant_website(self):
        urls = (
            "https://tourism.hccg.gov.tw/chtravel/app/travel/view?id=30&serno=first",
            "https://tourism.hccg.gov.tw/chtravel/app/travel/view?id=30&serno=second",
            "https://travel.hsinchu.gov.tw/Food/Content/restaurant",
            "https://meethakka.tycg.gov.tw/guideDetail.aspx?restaurant_id=23",
            "https://TOURISM.HCCG.GOV.TW./chtravel/app/travel/view?id=30",
            "https://miaolitravel.net/article.aspx?sNo=04004675",
            "https://www.miaolitravel.net/article.aspx?sNo=04004676",
            "https://khh.travel/zh-tw/shop/gourmet/1080/",
            "https://inline.app/booking/example-restaurant",
        )
        rows, cursor, done = source.taiwan_food_leads(
            "", lambda: [item(index, WebsiteURL=url) for index, url in enumerate(urls, start=1)]
        )
        self.assertEqual((rows, cursor, done), ([], "", True))

    def test_intermediary_filter_preserves_independent_business_domains_and_provenance(self):
        records = [item(1, WebsiteURL="https://restaurant.example.org/menu?lang=en", CuisineClasses=[103]),
                   item(2, WebsiteURL="https://khh.travel.example.org/restaurant", CuisineClasses=[116])]
        rows, _, _ = source.taiwan_food_leads("", lambda: records)
        self.assertEqual([row["website"] for row in rows],
                         ["https://restaurant.example.org/menu", "https://khh.travel.example.org/restaurant"])
        self.assertEqual([row["signals"]["source_record_id"] for row in rows],
                         [record["RestaurantID"] for record in records])
        self.assertEqual([row["signals"]["source_cuisine_classes"] for row in rows], [[103], [116]])

    def test_license_and_source_identity_are_preserved_without_guessing_email(self):
        rows, _, _ = source.taiwan_food_leads("", lambda: [item()])
        self.assertEqual(rows[0]["country"], "TW")
        self.assertEqual(rows[0]["industry"], "Restaurants & Food Venues")
        self.assertEqual(rows[0]["source_ref"], source.DATASET)
        self.assertEqual(rows[0]["signals"]["source_license"], source.LICENSE)
        self.assertEqual(rows[0]["phone"], "+886-2-12345678")
        self.assertNotIn("email", rows[0])

    def test_malformed_empty_and_wrong_cursor_fail_instead_of_finishing_cycle(self):
        for records in ([], {}, [None], [{"RestaurantName": "Missing stable ID"}]):
            with self.assertRaises(ValueError):
                source.taiwan_food_leads("", lambda: records)
        with self.assertRaises(ValueError):
            source.taiwan_food_leads("Hotel_123", lambda: [item()])


if __name__ == "__main__":
    unittest.main()
