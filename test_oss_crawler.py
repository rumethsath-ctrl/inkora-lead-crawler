import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import oss_crawler


class CrawlOrderTests(unittest.TestCase):
    cities = {
        "US": {"US1": None, "US2": None, "US3": None},
        "GB": {"GB1": None, "GB2": None},
        "CA": {"CA1": None},
    }

    def jobs(self, industries, city="", count=2, offset=0):
        with patch.object(oss_crawler, "CITIES", self.cities):
            return list(oss_crawler.crawl_jobs(["US", "GB", "CA"], industries, city, count, offset))

    def test_city_positions_interleave_countries_for_each_industry(self):
        self.assertEqual(self.jobs(["dental", "hotel"]), [
            ("US", "US1", "dental"), ("GB", "GB1", "dental"), ("CA", "CA1", "dental"),
            ("US", "US1", "hotel"), ("GB", "GB1", "hotel"), ("CA", "CA1", "hotel"),
            ("US", "US2", "dental"), ("GB", "GB2", "dental"),
            ("US", "US2", "hotel"), ("GB", "GB2", "hotel"),
        ])

    def test_offset_rotates_country_and_keeps_existing_city_rotation(self):
        self.assertEqual(self.jobs(["dental"], offset=1), [
            ("GB", "GB1", "dental"), ("CA", "CA1", "dental"), ("US", "US3", "dental"),
            ("GB", "GB2", "dental"), ("US", "US1", "dental"),
        ])
        self.assertEqual([self.jobs(["dental"], offset=i)[0][0] for i in range(4)],
                         ["US", "GB", "CA", "US"])

    def test_explicit_city_is_preserved_and_offset_still_reorders_countries(self):
        self.assertEqual(self.jobs(["dental"], city="Selected", count=99, offset=2), [
            ("CA", "Selected", "dental"), ("US", "Selected", "dental"), ("GB", "Selected", "dental"),
        ])

    def test_budget_writes_partial_csv_and_does_not_claim_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "leads.csv"
            args = ["oss_crawler.py", "--country", "US,GB", "--industry", "dental", "--offset", "0",
                    "--budget-min", "1", "--csv", str(output), "--dry-run"]
            lead = {"business_name": "Fixture Clinic", "country": "US", "city": "US1"}
            with (
                patch.object(oss_crawler, "CITIES", self.cities),
                patch("sys.argv", args),
                patch.object(oss_crawler.time, "time", side_effect=[0, 0, 60]),
                patch.object(oss_crawler.time, "sleep"),
                patch.object(oss_crawler, "discover", return_value=[lead]) as discover,
                patch.object(oss_crawler, "enrich", side_effect=lambda row, _: row),
                patch.object(oss_crawler, "send") as send,
                patch.object(oss_crawler, "log") as log,
            ):
                self.assertEqual(oss_crawler.main(), 0)
            discover.assert_called_once_with("US", "US1", "dental", 25)
            send.assert_not_called()
            messages = [call.args[0] for call in log.call_args_list]
            self.assertIn("time budget of 1 minutes reached: stopped before starting another city", messages)
            self.assertFalse(any("everything found was sent" in message for message in messages))
            with output.open(encoding="utf-8-sig") as file:
                self.assertEqual([row["business_name"] for row in csv.DictReader(file)], ["Fixture Clinic"])
