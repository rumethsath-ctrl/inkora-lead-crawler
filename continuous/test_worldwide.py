import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from extended_regions import extended_regions
from overture_source import Area, region_files
from world_regions import _overlaps
from worldwide import areas, places, registry_pages


class WorldwideTests(unittest.TestCase):
    def test_regions_cover_additional_markets_and_prioritize_lk(self):
        regions = areas()
        self.assertGreaterEqual(len({region.country for region in regions}), 200)
        self.assertEqual(regions[0].country, "LK")
        self.assertNotIn("US", {region.country for region in regions})
        self.assertEqual(len(regions), len(set(regions)))

    def test_extra_areas_include_established_countries_and_preserve_original_queue(self):
        original = areas()
        extra = [Area(*area) for area in extended_regions()]
        countries = {area.country for area in extra}
        self.assertTrue({"US", "GB", "CA", "AU", "AE"} <= countries)
        self.assertEqual(len(extra), len(set(extra)))
        for region in extra:
            self.assertFalse(any(
                region.country == item.country and _overlaps(region.bbox, item.bbox) for item in original
            ))

    def test_index_accepts_only_the_dated_official_place_assets(self):
        area = Area("LK", "Colombo", (79.8, 6.8, 79.9, 7))
        db = Mock()
        path = "https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com/release/2026-11-18.0/theme=places/type=place/part-00000.zstd.parquet"
        db.execute.return_value.fetchall.return_value = [(path,)]
        self.assertEqual(region_files(db, "2026-11-18.0", area), [path])
        db.execute.return_value.fetchall.return_value = [("https://other.example.org/part-00000.parquet",)]
        with self.assertRaises(ValueError):
            region_files(db, "2026-11-18.0", area)

    def test_position_is_kept_for_retry_without_blocking_other_countries(self):
        state = {}
        source = SimpleNamespace(
            queue_id="fixture",
            areas=[SimpleNamespace(country="LK"), SimpleNamespace(country="IN")],
            fetch=Mock(side_effect=[([], json.dumps(["fixture", 0, "page-1"]), False),
                                    ([], "", True)]),
        )
        deliver = Mock(side_effect=[RuntimeError("retry"), {"saved": 0}])
        self.assertEqual(places(state, source, 2, deliver, Mock()), (2, 1))
        self.assertEqual(state["places"]["positions"], {})
        self.assertEqual(state["places"]["done"], [1])

    def test_registry_feed_failure_does_not_advance_its_cursor_or_block_another_feed(self):
        state = {"existing": {"cursor": "first", "due": 0}}
        providers = (
            ("existing", "failed-source", "Existing", Mock(return_value=([{"country": "FR"}], "next", False)), 1),
            ("australia", "working-source", "Australia", Mock(return_value=([{"country": "AU"}], "second", False)), 7),
        )
        deliver = Mock(side_effect=[RuntimeError("unacknowledged"), {"saved": 1}])
        with patch("worldwide.REGISTRIES", providers):
            self.assertEqual(registry_pages(state, deliver, Mock()), (2, 1))
        self.assertEqual(state["existing"]["cursor"], "first")
        self.assertGreater(state["existing"]["due"], 0)
        self.assertEqual(state["australia"], {"cursor": "second", "due": 0})


if __name__ == "__main__":
    unittest.main()
