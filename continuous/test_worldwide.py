import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from extended_regions import extended_regions
from overture_source import Area, OverturePlacesSource, OvertureQueryError, normalize, region_files
from world_regions import _overlaps
from worldwide import areas, places, publish, registry_pages, sharded_source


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

    def test_multiple_collectors_share_no_areas_and_keep_previous_cursors(self):
        regions = areas()[:10]
        full = OverturePlacesSource(areas=regions)
        previous = {"queue": full.queue_id, "next": 8, "done": [0, 7],
                    "positions": {"1": "first", "4": "second"}, "due": 0}
        covered = []
        for shard in range(4):
            state = {"places": previous}
            worker = sharded_source(state, "places", regions, shard, 4)
            covered.extend(worker.areas)
            self.assertEqual(state["places"]["queue"], worker.queue_id)
            if shard == 0:
                self.assertEqual(state["places"]["next"], 2)
                self.assertEqual(state["places"]["positions"], {"1": "second"})
                self.assertEqual(state["places"]["done"], [0])
            if shard == 1:
                self.assertEqual(state["places"]["positions"], {"0": "first"})
            if shard == 3:
                self.assertEqual(state["places"]["done"], [1])
        self.assertCountEqual(covered, regions)
        self.assertEqual(previous["positions"], {"1": "first", "4": "second"})

    def test_acknowledged_inserts_are_never_inferred_from_saved_total(self):
        rows = [{"website": "https://example.org"}]
        responses = (
            ({"ok": True, "received": 1, "saved": 1, "inserted": 0, "updated": 1}, (0, 1)),
            ({"ok": True, "received": 1, "saved": 1}, (None, None)),
        )
        for response, expected in responses:
            with patch("worldwide.build_opener"), patch("worldwide.json.load", return_value=response):
                counts = publish("https://example.org", "local-fixture", "testing", rows)
                self.assertEqual((counts["inserted"], counts["updated"]), expected)

    def test_new_sector_labels_do_not_fall_back_to_broader_industries(self):
        record = (
            "5e6a85d8-8f57-4e55-a853-74d4a4725250", "Sample optometry", "outpatient_care_facility",
            {"primary": "optometry", "hierarchy": ["outpatient_care_facility", "optometry"]},
            {}, ["https://optometry.example.org"], [], "", [{"provider": "foursquare"}],
        )
        result = normalize(record, areas()[0], "2026-11-18.0")
        self.assertEqual(result["industry"], "Optometry")

    def test_due_failed_region_retries_without_resetting_the_scan(self):
        state = {"places": {"queue": "fixture", "next": 1, "positions": {"0": "old-page"},
                            "done": [], "retry": {"0": 100}}}
        regions = [SimpleNamespace(country=country) for country in ("BW", "CO", "SG")]
        source = SimpleNamespace(queue_id="fixture", areas=regions,
                                 fetch=Mock(return_value=([], "", True)))
        with patch("worldwide.time.time", return_value=200):
            self.assertEqual(places(state, source, 2, Mock(return_value={"saved": 0}), Mock()), (2, 2))
        self.assertEqual(source.fetch.call_args_list[0].args[0], json.dumps(("fixture", 0, "old-page")))
        self.assertEqual(state["places"]["next"], 2)
        self.assertEqual(state["places"]["retry"], {})

    def test_query_failure_diagnostic_omits_provider_exception_text(self):
        error = OvertureQueryError("IO Error: HTTP request details which should not be logged")
        self.assertEqual(str(error), "Overture remote read failed")


if __name__ == "__main__":
    unittest.main()
