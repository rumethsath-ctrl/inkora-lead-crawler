import csv
import io
import unittest
from unittest.mock import patch

from ireland_tourism_source import DATASET, LICENCE, ireland_tourism_leads


def record(name="Market Café", site="www.market.example.org", tags="Activity,Food and Drink,Cafe"):
    return {
        "Name": name, "Url": site, "Address": "Main Street, Kilkenny, R95 A1B2",
        "County": "Kilkenny", "Tags": tags, "Telephone": "+353000000",
    }


def records(*rows):
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=list(record()))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


class IrelandTourismTests(unittest.TestCase):
    def test_uses_the_business_website_and_licensed_attribution(self):
        data = records(record(), record())
        leads, cursor, done = ireland_tourism_leads("", lambda: data)
        self.assertEqual(len(leads), 1)
        lead = leads[0]
        self.assertEqual(lead["website"], "https://www.market.example.org")
        self.assertEqual((lead["city"], lead["region"], lead["country"]), ("Kilkenny", "Kilkenny", "IE"))
        self.assertEqual(lead["industry"], "Restaurants & Cafés")
        self.assertEqual(lead["source_ref"], DATASET)
        self.assertEqual(lead["signals"]["source_license"], LICENCE)
        self.assertIn("Fáilte Ireland", lead["signals"]["source_attribution"])
        self.assertNotIn("phone", lead)
        self.assertEqual(cursor, "")
        self.assertTrue(done)

    def test_excludes_unrelated_attractions_and_non_business_destinations(self):
        data = records(
            record(tags="Activity,Food and Drink,Food Shops"),
            record(tags="Restaurant", site="http://192.168.0.1/"),
            record(tags="Restaurant", site="https://facebook.com/sample"),
            record(tags="Restaurant", site="https://www.tiktok.com/@sample"),
            record(tags="Café", site="https://www.reddit.com/r/sample"),
            {**record(tags="Restaurant"), "County": "Antrim"},
            record(name="Café Exemplar", site="https://cafe.example.org/", tags="Activity Food and Drink Café"),
        )
        leads, _, _ = ireland_tourism_leads("", lambda: data)
        self.assertEqual([lead["business_name"] for lead in leads], ["Café Exemplar"])

    def test_keyset_resume_survives_source_reordering(self):
        rows = [record(name=f"Restaurant {i}", site=f"https://rest{i}.example.org") for i in range(3)]
        with patch("ireland_tourism_source.PAGE_SIZE", 2):
            first, cursor, done = ireland_tourism_leads("", lambda: records(*rows))
            self.assertFalse(done)
            self.assertEqual(len(cursor), 64)
            next_page, following, done = ireland_tourism_leads(cursor, lambda: records(*reversed(rows)))
        self.assertTrue(done)
        self.assertEqual(following, "")
        self.assertEqual(len(next_page), 1)
        self.assertEqual(len({lead["website"] for lead in first + next_page}), 3)

    def test_rejects_bad_csv_schema_and_invalid_cursor(self):
        with self.assertRaises(ValueError):
            ireland_tourism_leads("", lambda: "unexpected,columns\n")
        with self.assertRaises(ValueError):
            ireland_tourism_leads("not a cursor", lambda: records())

    @patch("ireland_tourism_source.urlopen")
    def test_official_csv_read_is_bounded_and_handles_a_utf8_bom(self, urlopen):
        data = records(record())
        response = urlopen.return_value.__enter__.return_value
        response.read.return_value = data.encode("utf-8-sig")
        self.assertEqual(ireland_tourism_leads("")[0][0]["business_name"], "Market Café")
        self.assertEqual(urlopen.call_args.args[0].full_url,
                         "https://failteireland.azure-api.net/opendata-api/v2/attractions/csv")
        response.read.assert_called_once_with(4_000_001)
