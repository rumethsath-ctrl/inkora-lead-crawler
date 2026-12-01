import json
import unittest
from datetime import date
from urllib.parse import parse_qs, urlsplit
from unittest.mock import MagicMock, patch

import ny_health_source as source


TODAY = date(2026, 12, 1)


def facility(identifier="123", **overrides):
    return {
        "fac_id": identifier, "facility_name": "Community Clinic", "fac_desc_short": "DTC",
        "city": "Bronx", "state": "New York", "fac_zip": "10453",
        "web_site": "www.clinic.example.net#http://www.clinic.example.net/#",
        "fac_phone": "0123456789", "fac_email": "private@example.net", **overrides,
    }


class NyHealthSourceTests(unittest.TestCase):
    def test_preserves_verified_organization_fields_and_publisher_notice(self):
        leads, cursor, done = source.ny_health_leads("", lambda _: [facility()], TODAY)
        self.assertEqual((cursor, done), ("", True))
        self.assertEqual(len(leads), 1)
        lead = leads[0]
        self.assertEqual((lead["country"], lead["region"], lead["city"]), ("US", "New York", "Bronx"))
        self.assertEqual(lead["industry"], "Medical Clinics")
        self.assertEqual(lead["website"], "http://www.clinic.example.net/")
        self.assertEqual(lead["postcode"], "10453")
        self.assertEqual(lead["signals"]["source_record_id"], "123")
        self.assertIn(source.DISCLAIMER, lead["signals"]["source_attribution"])
        self.assertIn("2026-12-01", lead["signals"]["source_attribution"])
        self.assertEqual(parse_qs(urlsplit(lead["source_ref"]).query), {"fac_id": ["123"]})
        self.assertNotIn("phone", lead)
        self.assertNotIn("email", lead)

    def test_filters_missing_and_non_business_sites(self):
        rows = [
            facility("1", state="Connecticut"),
            facility("2", web_site="https://healthgrades.com/provider/xyz"),
            facility("3", web_site="https://profiles.health.ny.gov/hospital/view/3"),
            facility("4", web_site="https://127.0.0.1/"),
            facility("5", web_site="contact@example.net"),
            facility("6", web_site=""),
            facility("7", fac_desc_short="Unknown"),
        ]
        self.assertEqual(source.ny_health_leads("", lambda _: rows, TODAY), ([], "", True))

    def test_cursor_advances_across_filtered_rows(self):
        with patch.object(source, "PAGE_SIZE", 2):
            page = [facility("1"), facility("2", web_site="")]
            next_page = lambda after: {0: page, 2: [facility("3", web_site="www.clinic.example.net")]}[after]
            leads, cursor, done = source.ny_health_leads("", next_page, TODAY)
            self.assertEqual((len(leads), cursor, done), (1, "2", False))
            leads, cursor, done = source.ny_health_leads(cursor, next_page, TODAY)
            self.assertEqual((len(leads), cursor, done), (1, "", True))
            self.assertEqual(leads[0]["website"], "https://www.clinic.example.net")

    def test_fails_closed_on_invalid_cursor_or_source_page(self):
        def fail_fetch(_):
            self.fail("Invalid cursor must be rejected before fetch")

        for cursor in (None, "0", "1 OR 1=1", "-2"):
            with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                source.ny_health_leads(cursor, fail_fetch, TODAY)
        for page in ({"message": "outage"}, [facility("1"), facility("1")], [facility("2"), facility("1")]):
            with self.subTest(page=page), self.assertRaises(ValueError):
                source.ny_health_leads("", lambda _: page, TODAY)

    def test_builds_a_bounded_keyless_query_without_contact_columns(self):
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = json.dumps([]).encode()
        with patch.object(source, "build_opener", return_value=opener):
            self.assertEqual(source._get_page(123), [])
        request = opener.open.call_args.args[0]
        url = urlsplit(request.full_url)
        self.assertEqual(url.netloc, "health.data.ny.gov")
        self.assertEqual(parse_qs(url.query), {
            "$select": [source.FIELDS],
            "$where": ["fac_id > 123 AND web_site IS NOT NULL"],
            "$order": ["fac_id ASC"],
            "$limit": ["100"],
        })
        self.assertNotIn("phone", source.FIELDS)
        self.assertNotIn("email", source.FIELDS)


if __name__ == "__main__":
    unittest.main()
