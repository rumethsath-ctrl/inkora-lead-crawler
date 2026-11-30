import io
import json
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from netherlands_education_source import LICENCE, PAGE_SIZE, RESOURCES, netherlands_education_leads


class NetherlandsEducationTests(unittest.TestCase):
    @staticmethod
    def response(rows, total, resource=RESOURCES[0][0]):
        return io.BytesIO(json.dumps({
            "success": True, "result": {"resource_id": resource, "records": rows, "total": total},
        }).encode())

    @staticmethod
    def row(identifier, website="School.nl/contact?ref=source"):
        return {
            "_id": identifier, "INSTELLINGSCODE": "12AB", "VESTIGINGSCODE": "12AB00",
            "VESTIGINGSNAAM": "De Regenboog", "PLAATSNAAM": "Utrecht",
            "PROVINCIE": "Utrecht", "TELEFOONNUMMER": "030 123 4567", "INTERNETADRES": website,
            "E-MAIL": "private@school.nl",
        }

    def test_keeps_organisation_website_and_attribution_and_ignores_other_contacts(self):
        rows = [self.row(1), self.row(2, "https://facebook.com/school"), self.row(3, "")]
        with patch("netherlands_education_source.urlopen", return_value=self.response(rows, 3)) as open_url:
            leads, cursor, done = netherlands_education_leads("")
        query = parse_qs(urlsplit(open_url.call_args.args[0].full_url).query)
        self.assertEqual(query["sort"], ["_id asc"])
        self.assertEqual(query["offset"], ["0"])
        self.assertEqual(query["limit"], [str(PAGE_SIZE)])
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["country"], "NL")
        self.assertEqual(leads[0]["website"], "https://school.nl/contact")
        self.assertEqual(leads[0]["phone"], "030 123 4567")
        self.assertEqual(leads[0]["signals"]["source_license"], LICENCE)
        self.assertIn("primary", leads[0]["signals"]["source_attribution"])
        self.assertNotIn("private@", json.dumps(leads))
        evidence = parse_qs(urlsplit(leads[0]["source_ref"]).query)
        self.assertEqual(json.loads(evidence["filters"][0]), {
            "INSTELLINGSCODE": "12AB", "VESTIGINGSCODE": "12AB00",
        })
        self.assertEqual((cursor, done), ("1:0", False))

    def test_resumes_pages_even_when_rows_lack_a_usable_website(self):
        rows = [self.row(identifier, "") for identifier in range(PAGE_SIZE + 1, 2 * PAGE_SIZE + 1)]
        with patch("netherlands_education_source.urlopen", return_value=self.response(rows, 2 * PAGE_SIZE + 1)) as open_url:
            self.assertEqual(netherlands_education_leads(f"0:{PAGE_SIZE}"), ([], f"0:{2 * PAGE_SIZE}", False))
        self.assertEqual(parse_qs(urlsplit(open_url.call_args.args[0].full_url).query)["offset"], [str(PAGE_SIZE)])

    def test_finishes_after_secondary_resource(self):
        resource = RESOURCES[1][0]
        with patch("netherlands_education_source.urlopen", return_value=self.response([self.row(1)], 1, resource)):
            leads, cursor, done = netherlands_education_leads("1:0")
        self.assertEqual((cursor, done), ("", True))
        self.assertIn("secondary", leads[0]["signals"]["source_attribution"])

    def test_rejects_incomplete_or_unordered_pages_for_retry(self):
        fixtures = (([self.row(1)], 2), ([self.row(2), self.row(1)], 2), ([None], 1))
        for rows, total in fixtures:
            with self.subTest(rows=rows), patch(
                "netherlands_education_source.urlopen", return_value=self.response(rows, total)
            ):
                with self.assertRaises(ValueError):
                    netherlands_education_leads("")

    def test_rejects_invalid_cursor_before_network_call(self):
        with patch("netherlands_education_source.urlopen") as open_url:
            for cursor in ("../../0", "2:0", "0:-1", "01:0", "0:100000", None):
                with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                    netherlands_education_leads(cursor)
        open_url.assert_not_called()
