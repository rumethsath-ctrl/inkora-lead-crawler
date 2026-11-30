import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from datatourisme_source import (CATEGORIES, CONTACTS, CREATOR, MUNICIPALITY, NAME, PAGE_SIZE,
                                REFERENCE, SECTORS, UPDATED, datatourisme_leads)


def poi(number=1, category="Hotel", website="https://hotel.example.org/book"):
    return {
        NAME: "Hôtel Exemple",
        CATEGORIES: f"http://schema.org/{category}|https://www.datatourisme.fr/ontology/core#{category}",
        CONTACTS: f"mailto:private@example.org#{website}",
        MUNICIPALITY: "75001#Paris",
        REFERENCE: f"https://data.datatourisme.fr/19/{number:08x}-1234-1234-1234-123456789012",
        CREATOR: "Office de tourisme",
        UPDATED: "2026-11-15",
    }


class DatatourismeTests(unittest.TestCase):
    def test_business_normalized_with_provenance_without_direct_contacts(self):
        fetch = Mock(return_value={"data": [poi()], "meta": {"total": 1}})
        leads, cursor, done = datatourisme_leads("", fetch)
        self.assertEqual(len(leads), 1)
        (lead,) = leads
        self.assertEqual(lead["website"], "https://hotel.example.org/book")
        self.assertEqual(lead["source_ref"], poi()[REFERENCE])
        self.assertEqual((lead["industry"], lead["city"], lead["country"]), ("Hotels", "Paris", "FR"))
        self.assertIn("Office de tourisme", lead["signals"]["source_attribution"])
        self.assertIn("2026-11-15", lead["signals"]["source_attribution"])
        self.assertNotIn("private@", json.dumps(lead))
        self.assertFalse(done)
        fetch.assert_called_once_with(SECTORS[0][2], "Hotel", "")
        self.assertEqual(json.loads(cursor)[0], 1)

    def test_food_queue_checks_exact_classes_and_public_business_website(self):
        payload = {"data": [
            poi(1, "CafeOrTeahouse", "https://example.org/cafe"),
            poi(2, "HotelRestaurant"),
            poi(3, "Bakery"),
            poi(4, "Restaurant", "https://example.test"),
            poi(5, "Restaurant", "https://facebook.com/somepage"),
            poi(6, "Restaurant", "https://192.168.1.1"),
            {**poi(7, "Restaurant"), UPDATED: None},
        ], "meta": {"total": 7}}
        cursor = json.dumps([1, [None] + [""] * (len(SECTORS) - 1)])
        leads, _, _ = datatourisme_leads(cursor, Mock(return_value=payload))
        self.assertEqual([(lead["industry"], lead["website"]) for lead in leads],
                         [("Restaurants & Cafés", "https://example.org/cafe")])

    def test_cursor_rotates_and_uses_last_source_id_as_lower_bound(self):
        page = [poi(index + 1) for index in range(PAGE_SIZE)]
        fetch = Mock(return_value={"data": page, "meta": {"total": PAGE_SIZE + 1}})
        leads, cursor, done = datatourisme_leads("", fetch)
        self.assertEqual(len(leads), PAGE_SIZE)
        self.assertFalse(done)
        next_sector, positions = json.loads(cursor)
        self.assertEqual(next_sector, 1)
        self.assertEqual(positions[0], page[-1][REFERENCE])

        previous = json.dumps([0, [positions[0]] + [None] * (len(SECTORS) - 1)])
        last_page = poi(PAGE_SIZE + 1)
        fetch.return_value = {"data": [last_page], "meta": {"total": 1}}
        ending_leads, end, done = datatourisme_leads(previous, fetch)
        self.assertEqual(ending_leads[0]["source_ref"], last_page[REFERENCE])
        self.assertEqual(end, "")
        self.assertTrue(done)
        self.assertEqual(fetch.call_args.args, (SECTORS[0][2], "Hotel", page[-1][REFERENCE]))

    def test_malformed_or_repeated_cursor_page_cannot_advance(self):
        with self.assertRaises(ValueError):
            datatourisme_leads("[999, []]", Mock())
        for rows, total in (([poi()], 2), ([poi(2), poi(1)], 2), ([{REFERENCE: ""}], 1)):
            with self.subTest(rows=rows):
                with self.assertRaises(ValueError):
                    datatourisme_leads("", Mock(return_value={"data": rows, "meta": {"total": total}}))

    @patch("datatourisme_source.urlopen")
    def test_api_request_is_bounded_to_one_official_page(self, urlopen):
        urlopen.return_value.__enter__.return_value.read.return_value = b'{"data":[],"meta":{"total":0}}'
        datatourisme_leads("")
        request = urlopen.call_args.args[0]
        self.assertIn(f"/{SECTORS[0][2]}/data/?", request.full_url)
        self.assertIn("page_size=200", request.full_url)
        self.assertIn("URI_ID_du_POI__sort=asc", request.full_url)
        self.assertIn("Contacts_du_POI__contains=http", request.full_url)
        self.assertIn("Categories_de_POI__contains=Hotel", request.full_url)

        prior_id = poi()[REFERENCE]
        cursor = json.dumps([1, [None, prior_id] + [None] * (len(SECTORS) - 2)])
        datatourisme_leads(cursor)
        query = parse_qs(urlsplit(urlopen.call_args.args[0].full_url).query)
        self.assertEqual(query["URI_ID_du_POI__strictly_greater"], [prior_id])
        self.assertIn("Categories_de_POI__contains.Restaurant", query["or"][0])
