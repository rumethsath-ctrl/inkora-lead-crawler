import json
import unittest
from unittest.mock import Mock

import uk_food_source as source


def item(identifier=123, kind=1):
    return {"FHRSID": identifier, "BusinessName": "Example restaurant", "BusinessTypeID": kind,
            "BusinessType": "Restaurant/Cafe/Canteen" if kind == 1 else "Takeaway/sandwich shop",
            "AddressLine1": "10 Example Road", "AddressLine2": "", "AddressLine3": "Leeds", "AddressLine4": "",
            "PostCode": "LS1 1AA", "Phone": "", "LocalAuthorityName": "Leeds",
            "LocalAuthorityEmailAddress": "regulator@council.example.org", "LocalAuthorityWebSite": "https://council.example.org"}


def page(items, number=1, total=2):
    return {"establishments": items, "meta": {"returncode": "OK", "pageNumber": number,
            "totalPages": total, "itemCount": len(items)}}


class UKFoodTests(unittest.TestCase):
    def test_missing_business_contacts_are_retained_without_regulator_contact_substitution(self):
        rows, cursor, done = source.uk_food_leads("", lambda kind, number: page([item(kind, kind)]))
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertIsNone(row["website"])
            self.assertEqual(row["contact_status"], "website_needed")
            self.assertEqual(row["postcode"], "LS1 1AA")
            self.assertNotIn("email", row)
            self.assertNotIn("council.example.org", json.dumps(row))
            self.assertEqual(row["source_ref"], source.API + "/" + row["source_record_id"])
        self.assertFalse(done)
        self.assertEqual(json.loads(cursor)["pages"], {"1": 2, "7844": 2})

    def test_independent_food_types_resume_without_replaying_completed_category(self):
        response = Mock(side_effect=[page([item(1)], total=1), page([item(2, 7844)])])
        _, cursor, done = source.uk_food_leads("", response)
        self.assertEqual(json.loads(cursor)["pages"], {"7844": 2})
        self.assertFalse(done)
        next_fetch = Mock(return_value=page([item(3, 7844)], number=2, total=2))
        rows, after, finished = source.uk_food_leads(cursor, next_fetch)
        next_fetch.assert_called_once_with(7844, 2)
        self.assertEqual(rows[0]["source_record_id"], "3")
        self.assertTrue(finished)
        self.assertEqual(after, "")

    def test_unexpected_filter_result_or_page_is_not_silently_accepted(self):
        for result in (page([item(1, 7843)]), page([item()], number=3), page([], total=2)):
            with self.assertRaises(ValueError):
                source.uk_food_leads("", lambda *args: result)

    def test_missing_id_or_name_blocks_cursor_advance(self):
        for replacement in ({"FHRSID": None}, {"BusinessName": ""}):
            broken = item()
            broken.update(replacement)
            with self.assertRaises(ValueError):
                source.uk_food_leads("", lambda *args: page([broken]))

    def test_malformed_ack_or_unsupported_cursor_fails(self):
        for result in ({}, {"establishments": [], "meta": {"returncode": "ERROR"}}):
            with self.assertRaises(ValueError):
                source.uk_food_leads("", lambda *args: result)
        for cursor in ('{"v":1,"pages":{"1":true}}', '{"v":1,"pages":{"7843":1}}', '1', '{}'):
            with self.assertRaises(ValueError):
                source.uk_food_leads(cursor, lambda *args: page([item()]))

    def test_failed_second_source_does_not_return_partial_cursor(self):
        fetch = Mock(side_effect=[page([item()]), RuntimeError("temporary source failure")])
        with self.assertRaises(RuntimeError):
            source.uk_food_leads("", fetch)
        self.assertEqual(fetch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
