import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from overture_source import Area, region_files
from worldwide import areas, places


class WorldwideTests(unittest.TestCase):
    def test_regions_cover_additional_markets_and_prioritize_lk(self):
        regions = areas()
        self.assertGreaterEqual(len({region.country for region in regions}), 200)
        self.assertEqual(regions[0].country, "LK")
        self.assertNotIn("US", {region.country for region in regions})
        self.assertEqual(len(regions), len(set(regions)))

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


if __name__ == "__main__":
    unittest.main()
