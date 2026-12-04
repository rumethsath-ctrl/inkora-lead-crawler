import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from extended_regions import extended_regions
from test_datatourisme_source import DatatourismeTests  # Included in the existing worldwide CI suite.
from test_ireland_tourism_source import IrelandTourismTests
from test_netherlands_education_source import NetherlandsEducationTests
from test_peru_hospitality_source import PeruHospitalityTests
from test_south_tyrol_food_source import SouthTyrolFoodTests
from test_taiwan_food_source import TaiwanFoodTests
from test_uk_food_source import UKFoodTests
from overture_source import (COMMERCIAL_CATEGORIES, Area, OverturePlacesSource, OvertureQueryError,
                             normalize, region_files)
from world_regions import _overlaps
from worldwide import (COMMERCIAL_SOURCE, RESTAURANT_SOURCE, RETAINED_FOOD_SOURCE, areas, commercial_source,
                       coverage_summary, main, places, publish, record_coverage, registry_pages, research_areas,
                       restaurant_source, retained_food_listing, sharded_source, verify_saved)


class WorldwideTests(unittest.TestCase):
    def test_official_food_register_without_site_is_retained_with_explicit_identity(self):
        row = {"business_name": "Named restaurant", "country": "GB", "industry": "Restaurants & Cafés",
               "source_record_id": "123", "source_ref": "https://api.ratings.food.gov.uk/Establishments/123",
               "website": None, "contact_status": "website_needed", "address": "10 Example Road", "postcode": "LS1 1AA"}
        response = {"ok": True, "received": 1, "saved": 1, "inserted": 1, "updated": 0, "website_needed": 1}
        output = io.StringIO()
        with patch("worldwide.build_opener") as opener, patch("worldwide.json.load", return_value=response), redirect_stdout(output):
            counts = publish("https://example.org", "fixture-only", RETAINED_FOOD_SOURCE, [row])
        self.assertIn("Website-needed research: retained=1; no email discovery queued", output.getvalue())
        request = opener.return_value.open.call_args.args[0]
        posted = json.loads(request.data)["leads"]
        self.assertEqual(posted[0]["source_record_id"], "123")
        self.assertEqual(posted[0]["address"], "10 Example Road")
        self.assertEqual(posted[0]["contact_status"], "website_needed")
        self.assertEqual(counts["saved"], 1)
        for key, value in (("source_ref", "https://other.example.org/123"), ("country", "US"),
                           ("source_record_id", "../123"), ("website", "invalid supplied website")):
            self.assertFalse(retained_food_listing(RETAINED_FOOD_SOURCE, {**row, key: value}))
        self.assertFalse(retained_food_listing("unreviewed-source", row))

    def test_no_site_from_other_source_is_not_silently_promoted(self):
        with patch("worldwide.build_opener") as opener:
            result = publish("https://example.org", "fixture-only", "other-source",
                             [{"business_name": "No provenance", "country": "GB"}])
        opener.return_value.open.assert_not_called()
        self.assertEqual(result["received"], 0)

    def test_missing_or_partial_registry_retention_ack_keeps_the_source_cursor(self):
        rows = [{"business_name": "Named restaurant", "country": "GB", "industry": "Restaurants & Cafés",
                 "source_record_id": str(i), "source_ref": "https://api.ratings.food.gov.uk/Establishments/" + str(i),
                 "website": None, "contact_status": "website_needed"} for i in (123, 124)]
        replies = [
            {"ok": True, "received": 2, "saved": 0},
            {"ok": True, "received": 2, "saved": 2},
            {"ok": True, "received": 2, "saved": 1, "website_needed": 1},
            {"ok": True, "received": 2, "saved": 2, "website_needed": True},
        ]
        registry = ("uk_fsa_restaurants", RETAINED_FOOD_SOURCE, "UK FSA", lambda cursor: (rows, "next", False), 7)
        for response in replies:
            with self.subTest(response=response):
                state = {"uk_fsa_restaurants": {"cursor": "original", "due": 0}}
                with patch("worldwide.REGISTRIES", [registry]), patch("worldwide.build_opener"), \
                        patch("worldwide.json.load", return_value=response), redirect_stdout(io.StringIO()):
                    result = registry_pages(state, lambda source, batch: publish("https://example.org", "fixture-only", source, batch), lambda _: None)
                self.assertEqual(result, (1, 0))
                self.assertEqual(state["uk_fsa_restaurants"]["cursor"], "original")

    def test_research_readback_accepts_only_identified_retained_food_records_without_site(self):
        row = {"id": "one", "business_name": "Named restaurant", "country": "GB", "industry": "Restaurants & Cafés",
               "source_name": RETAINED_FOOD_SOURCE, "source_record_id": "123", "website": None,
               "source_ref": "https://api.ratings.food.gov.uk/Establishments/123", "contact_status": "website_needed"}
        pages = [{"ok": True, "leads": [row]}] + [{"ok": True, "leads": []}] * 17
        with patch("worldwide.build_opener"), patch("worldwide.json.load", side_effect=pages), redirect_stdout(io.StringIO()):
            verify_saved("https://example.org", "fixture-only")
        with patch("worldwide.build_opener"), patch("worldwide.json.load", return_value={"ok": True, "leads": [{**row, "source_record_id": ""}]}), self.assertRaises(RuntimeError):
            verify_saved("https://example.org", "fixture-only")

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

    def test_restaurants_keep_baseline_and_extended_coverage_without_duplicate_footprints(self):
        baseline = [
            ("US", "Original label", (-77.1, 38.8, -77.0, 38.9)),
            ("LK", "Colombo", (79.8, 6.8, 79.9, 6.9)),
        ]
        extra = [
            ("US", "Alias for the same footprint", baseline[0][2]),
            ("JP", "Tokyo", (139.7, 35.6, 139.8, 35.7)),
            ("US", "An overlapping area with new edges", (-77.05, 38.85, -76.95, 38.95)),
        ]
        with patch("worldwide.world_regions", return_value=baseline), \
                patch("worldwide.extended_regions", return_value=extra):
            regions = research_areas()
        self.assertEqual(len(regions), 4)
        self.assertEqual(regions[0].city, "Original label")
        self.assertEqual({region.country for region in regions}, {"US", "LK", "JP"})
        self.assertIn(Area(*extra[-1]), regions)

    def test_restaurant_shards_cover_all_geography_with_food_categories_only(self):
        regions = research_areas()
        self.assertTrue({"US", "GB", "CA", "AU", "AE"} <= {region.country for region in regions})
        covered = []
        for shard in range(4):
            source = restaurant_source({}, shard, 4)
            self.assertEqual(set(source.categories), {"restaurant", "cafe", "coffee_shop"})
            covered.extend(source.areas)
        self.assertCountEqual(covered, regions)
        self.assertEqual(len(covered), len({(area.country, area.bbox) for area in covered}))

    def test_commercial_shards_cover_configured_geography_and_use_published_roots(self):
        search_areas = research_areas()
        self.assertTrue({"US", "GB", "CA", "AU", "AE"} <= {area.country for area in search_areas})
        covered = []
        for shard in range(4):
            source = commercial_source({}, shard, 4)
            self.assertEqual(set(source.categories), set(COMMERCIAL_CATEGORIES))
            self.assertNotIn("community_and_government", source.categories)
            self.assertNotIn("geographic_entities", source.categories)
            self.assertEqual(source.page_size, 100)
            self.assertTrue(source.use_index)
            covered.extend(source.areas)
        self.assertCountEqual(covered, search_areas)
        self.assertEqual(len(covered), len({(area.country, area.bbox) for area in covered}))

    def test_commercial_scan_preserves_other_queue_positions(self):
        state = {
            key: {"queue": key + "-fixture", "next": 7, "positions": {"3": "existing-page"}, "done": [2]}
            for key in ("places", "expanded_places", "industry_places", "restaurant_places")
        }
        previous = deepcopy(state)
        state["commercial_places"] = {
            "queue": "commercial-fixture", "next": 0, "positions": {"0": "old-page"}, "done": [],
        }
        rows = [{"website": "https://store.example.org"}]
        source = SimpleNamespace(
            queue_id="commercial-fixture", areas=[SimpleNamespace(country="US")],
            fetch=Mock(return_value=(rows, json.dumps(["commercial-fixture", 0, "next-page"]), False)),
        )
        deliver = Mock(return_value={"received": 1, "saved": 1, "inserted": 1, "updated": 0})
        with redirect_stdout(io.StringIO()):
            result = places(state, source, 1, deliver, Mock(), key="commercial_places",
                            label="Commercial places", source_name=COMMERCIAL_SOURCE)
        self.assertEqual(result, (1, 1))
        self.assertEqual(json.loads(source.fetch.call_args.args[0]), ["commercial-fixture", 0, "old-page"])
        self.assertEqual(state["commercial_places"]["positions"], {"0": "next-page"})
        self.assertEqual({key: state[key] for key in previous}, previous)
        deliver.assert_called_once_with(COMMERCIAL_SOURCE, rows)

    def test_commercial_dry_run_counts_candidates_without_uploading_or_checkpointing(self):
        output = io.StringIO()

        def collect(_state, _source, runs, deliver, persist, **options):
            self.assertEqual(runs, 1)
            if options.get("key") == "commercial_places":
                self.assertEqual(options["source_name"], COMMERCIAL_SOURCE)
                deliver(COMMERCIAL_SOURCE, [{}, {}])
                persist({})
            return 1, 1

        with tempfile.TemporaryDirectory() as directory, \
                patch("sys.argv", ["worldwide.py", "--state", str(Path(directory) / "state.json"),
                                   "--areas", "1", "--extended-areas", "0", "--shard", "1", "--shards", "4",
                                   "--commercial-areas", "1", "--dry-run"]), \
                patch("worldwide.places", side_effect=collect) as places_call, \
                patch("worldwide.publish") as publisher, patch("worldwide.checkpoint") as checkpoint, \
                redirect_stdout(output):
            self.assertEqual(main(), 0)
        self.assertEqual(places_call.call_count, 2)
        publisher.assert_not_called()
        checkpoint.assert_not_called()
        self.assertIn("Commercial dry run: candidates=2", output.getvalue())

    def test_commercial_normalization_keeps_existing_industry_labels_and_attribution(self):
        area = Area("US", "Austin", (-97.8, 30.2, -97.7, 30.3))
        record = ("11111111-1111-1111-1111-111111111111", "Store", "grocery_store",
                  {"primary": "supermarket", "hierarchy": ["shopping", "grocery_store", "supermarket"]},
                  {"locality": "Austin"}, ["https://store.example.org"], [], None, [{"provider": "meta"}])
        result = normalize(record, area, "2026-11-18.0", broad_industries=True)
        self.assertEqual(result["industry"], "Grocery Store")
        self.assertEqual(result["signals"]["overture_providers"], {"meta": "CDLA-Permissive-2.0"})
        self.assertEqual(normalize(record, area, "2026-11-18.0")["industry"], "grocery_store")
        dental = record[:2] + ("dental_clinic", {"primary": "dental_clinic", "hierarchy": ["health_care", "dental_clinic"]}) + record[4:]
        self.assertEqual(normalize(dental, area, "2026-11-18.0", broad_industries=True)["industry"], "Dental Clinics")

    def test_restaurant_scan_resumes_its_page_without_changing_existing_queue_positions(self):
        state = {
            key: {"queue": key + "-fixture", "next": 7, "positions": {"3": "existing-page"}, "done": [2]}
            for key in ("places", "expanded_places", "industry_places")
        }
        previous = deepcopy(state)
        state["restaurant_places"] = {
            "queue": "restaurant-fixture", "next": 0, "positions": {"0": "old-page"}, "done": [],
        }
        rows = [{"website": "https://restaurant.example.org"}]
        source = SimpleNamespace(
            queue_id="restaurant-fixture", areas=[SimpleNamespace(country="US")],
            fetch=Mock(return_value=(rows, json.dumps(["restaurant-fixture", 0, "next-page"]), False)),
        )
        deliver = Mock(return_value={"received": 1, "saved": 1, "inserted": 0, "updated": 1})
        with redirect_stdout(io.StringIO()):
            result = places(state, source, 1, deliver, Mock(), key="restaurant_places",
                            label="Restaurants", source_name=RESTAURANT_SOURCE)
        self.assertEqual(result, (1, 1))
        self.assertEqual(json.loads(source.fetch.call_args.args[0]), ["restaurant-fixture", 0, "old-page"])
        self.assertEqual(state["restaurant_places"]["positions"], {"0": "next-page"})
        self.assertEqual({key: state[key] for key in previous}, previous)
        deliver.assert_called_once_with(RESTAURANT_SOURCE, rows)

    def test_coverage_records_outcome_and_retries_without_lead_data(self):
        state = {}
        area = SimpleNamespace(country="GB", city="Leeds")
        with patch("worldwide.time.time", return_value=100):
            record_coverage(state, RESTAURANT_SOURCE, area, "retry")
        with patch("worldwide.time.time", return_value=200):
            record_coverage(state, RESTAURANT_SOURCE, area, "saved", rows=3, saved=2)
        entry = state["coverage"][f"{RESTAURANT_SOURCE}:GB:Leeds"]
        self.assertEqual(entry, {"source": RESTAURANT_SOURCE, "country": "GB", "city": "Leeds",
                                 "status": "saved", "rows": 3, "saved": 2,
                                 "attempts": 2, "checked_at": 200})
        self.assertEqual(coverage_summary(state, RESTAURANT_SOURCE),
                         {"areas": 1, "countries": 1, "saved": 1, "empty": 0, "retry": 0})

    def test_restaurant_totals_count_acknowledged_inserts_and_updates_separately(self):
        acknowledgments = [
            {"received": 4, "saved": 3, "inserted": 2, "updated": 1},
            {"received": 2, "saved": 1, "inserted": 0, "updated": 1},
            {"received": 3, "saved": 2, "inserted": 1, "updated": 1},
        ]

        def collect(_state, _source, _runs, deliver, _persist, **options):
            if options.get("key") == "restaurant_places":
                self.assertEqual(options["source_name"], RESTAURANT_SOURCE)
                deliver(options["source_name"], [{}] * 2)
                deliver(options["source_name"], [{}] * 3)
            else:
                deliver("worldwide-overture", [{}] * 4)
            return 1, 1

        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, \
                patch("sys.argv", ["worldwide.py", "--state", str(Path(directory) / "state.json"),
                                   "--areas", "1", "--extended-areas", "0", "--restaurant-areas", "2"]), \
                patch.dict("os.environ", {"VERCEL_APP_URL": "https://app.example.org",
                                           "WEBHOOK_SECRET": "local-test-fixture-only"}), \
                patch("worldwide.registry_pages", return_value=(0, 0)), \
                patch("worldwide.places", side_effect=collect), \
                patch("worldwide.publish", side_effect=acknowledgments) as publisher, \
                redirect_stdout(output):
            self.assertEqual(main(), 0)
        self.assertEqual(publisher.call_count, 3)
        self.assertIn("Restaurant totals: received=5 saved=3 new=1 updated=2", output.getvalue())
        self.assertIn("Collector totals: received=9 saved=6 new=3 updated=3", output.getvalue())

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
        self.assertEqual(deliver.call_args_list[0].args[0], "worldwide-overture")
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

    def test_restaurant_queue_counts_are_logged_without_changing_delivery_counts(self):
        response = {"ok": True, "received": 2, "saved": 2, "inserted": 2, "updated": 0,
                    "contact_enrichment": {"queued": 1, "existing": 0, "deferred": 1, "failed": 1,
                                           "backlog_retained": 2, "backlog_manifests": 1,
                                           "status": "partial", "email": "private-contact@example.org"}}
        output = io.StringIO()
        with patch("worldwide.build_opener"), patch("worldwide.json.load", return_value=response), \
                redirect_stdout(output):
            counts = publish("https://example.org", "local-fixture", RESTAURANT_SOURCE,
                             [{"website": "https://example.org"}] * 2)
        self.assertEqual(counts, {"received": 2, "saved": 2, "inserted": 2, "updated": 0})
        self.assertEqual(output.getvalue().strip(),
                         "Restaurant enrichment queue: queued=1 existing=0 deferred=1 failed=1 backlog_retained=2 backlog_manifests=1 status=partial")
        self.assertNotIn("private-contact", output.getvalue())

    def test_invalid_optional_queue_metrics_do_not_change_delivery_or_leak_text(self):
        response = {"ok": True, "received": 1, "saved": 1, "inserted": 0, "updated": 1,
                    "contact_enrichment": {"queued": True, "existing": -1, "deferred": "private-value",
                                           "failed": None, "status": "private-status"}}
        output = io.StringIO()
        with patch("worldwide.build_opener"), patch("worldwide.json.load", return_value=response), \
                redirect_stdout(output):
            counts = publish("https://example.org", "local-fixture", RESTAURANT_SOURCE,
                             [{"website": "https://example.org"}])
        self.assertEqual(counts["saved"], 1)
        self.assertEqual(output.getvalue().strip(),
                         "Restaurant enrichment queue: queued=unknown existing=unknown deferred=unknown failed=unknown status=unknown")
        self.assertNotIn("private-", output.getvalue())

    def test_legacy_intake_response_does_not_invent_enrichment_metrics(self):
        response = {"ok": True, "received": 1, "saved": 1, "inserted": 1, "updated": 0}
        output = io.StringIO()
        with patch("worldwide.build_opener"), patch("worldwide.json.load", return_value=response), \
                redirect_stdout(output):
            counts = publish("https://example.org", "local-fixture", "testing",
                             [{"website": "https://example.org"}])
        self.assertEqual(counts["inserted"], 1)
        self.assertEqual(output.getvalue(), "")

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
