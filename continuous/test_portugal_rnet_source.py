import json
import unittest
from datetime import date
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import portugal_rnet_source as source


TODAY = date(2026, 12, 1)


def lodging(identifier=1, **overrides):
    return {"attributes": {
        "OBJECTID": identifier, "NrRNET": "1234", "Denominacao": "Hotel Exemplo",
        "TipologiaET": "Hotel", "Concelho": "Lisboa", "Distrito": "Lisboa",
        "Website": "www.hotel.example.net", "Email": "private@example.net", **overrides,
    }, "geometry": {"rings": []}}


class PortugalRnetSourceTests(unittest.TestCase):
    def test_published_establishment_metadata_and_attribution(self):
        page = {"features": [lodging(), lodging(2, TipologiaET="Agroturismo")]}
        rows, cursor, done = source.portugal_rnet_leads("", lambda _: page, TODAY)
        self.assertEqual((cursor, done), ("", True))
        lead = rows[0]
        self.assertEqual((lead["country"], lead["city"], lead["region"]), ("PT", "Lisboa", "Lisboa"))
        self.assertEqual(lead["business_name"], "Hotel Exemplo")
        self.assertEqual(lead["website"], "https://www.hotel.example.net")
        self.assertEqual((lead["industry"], rows[1]["industry"]), ("Hotels", "Tourist Accommodation"))
        self.assertEqual(lead["signals"]["source_record_id"], "1234")
        self.assertEqual(lead["signals"]["source_license"], source.LICENSE)
        self.assertIn(source.DATASET, lead["signals"]["source_attribution"])
        self.assertIn("2026-12-01", lead["signals"]["source_attribution"])
        self.assertEqual(parse_qs(urlsplit(lead["source_ref"]).query)["objectIds"], ["1"])
        self.assertNotIn("private@example.net", repr(lead))
        self.assertNotIn("geometry", lead)

    def test_advance_cursor_across_ineligible_website_rows(self):
        first = {"features": [lodging(), lodging(2, Website="https://partner.booking.com/test")],
                 "exceededTransferLimit": True}
        last = {"features": [lodging(3, Website="contact@example.net"), lodging(4, Website="127.0.0.1")]}
        fetch = lambda after: {0: first, 2: last}[after]
        rows, cursor, done = source.portugal_rnet_leads("", fetch, TODAY)
        self.assertEqual((len(rows), cursor, done), (1, "2", False))
        self.assertEqual(source.portugal_rnet_leads(cursor, fetch, TODAY), ([], "", True))

    def test_errors_keep_page_eligible_for_retry(self):
        pages = [
            {"error": {"code": 500}}, {"features": {}}, {"features": [], "exceededTransferLimit": True},
            {"features": [{"attributes": []}]}, {"features": [lodging(1), lodging(1)]},
            {"features": [lodging(2), lodging(1)]}, {"features": [lodging(True)]},
        ]
        for page in pages:
            with self.subTest(page=page), self.assertRaises(ValueError):
                source.portugal_rnet_leads("", lambda _: page, TODAY)
        for cursor in (None, "0", "1 OR 1=1", "-2"):
            with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                source.portugal_rnet_leads(cursor, lambda _: self.fail("Unexpected fetch"), TODAY)

    def test_builds_bounded_public_query_without_contact_fields(self):
        page = {"features": []}
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = json.dumps(page).encode()
        with patch.object(source, "build_opener", return_value=opener):
            self.assertEqual(source._get_page(123), page)
        request = opener.open.call_args.args[0]
        url = urlsplit(request.full_url)
        self.assertEqual(url.netloc, "geo.turismodeportugal.pt")
        self.assertEqual(parse_qs(url.query), {
            "f": ["json"], "where": ["OBJECTID > 123 AND Website IS NOT NULL"],
            "outFields": ["OBJECTID,NrRNET,Denominacao,TipologiaET,Website,Concelho,Distrito"],
            "orderByFields": ["OBJECTID ASC"], "resultOffset": ["0"],
            "resultRecordCount": ["100"], "returnGeometry": ["false"],
        })
        self.assertEqual(opener.open.call_args.kwargs, {"timeout": 20})
        opener.open.return_value.__enter__.return_value.read.assert_called_with(source.MAX_RESPONSE + 1)

    def test_rejects_response_over_size_limit(self):
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = b" " * (source.MAX_RESPONSE + 1)
        with patch.object(source, "build_opener", return_value=opener), self.assertRaises(ValueError):
            source._get_page(0)


if __name__ == "__main__":
    unittest.main()
