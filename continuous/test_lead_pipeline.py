import io
import json
import sqlite3
import unittest
from unittest.mock import Mock, patch

import lead_pipeline as pipeline
import oss_crawler


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE jobs (name TEXT PRIMARY KEY, cursor TEXT, due REAL)")
        self.row = {
            "business_name": "Local Park Hotel", "country": "CA",
            "website": "hotel.example.ca/contact#booking", "email": "info@hotel.example.ca",
            "source_ref": "https://www.quebec.ca/example", "source_attribution": "SIT Québec",
        }

    def test_source_provenance_and_host_filter(self):
        src = pipeline.Source("directory", Mock(), "CC BY 4.0")
        rows = pipeline.normalized([
            self.row,
            dict(self.row, website="https://www.facebook.com/hotel", email=""),
            dict(self.row, website="https://login@hotel.example.ca", email=""),
            dict(self.row, country="SG"),
            dict(self.row, website="", email="first.last@hotel.example.ca"),
        ], src)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["website"], "https://hotel.example.ca/contact")
        self.assertEqual(rows[0]["signals"]["source_attribution"], "SIT Québec")

    def test_cursor_moves_only_after_successful_delivery(self):
        read = Mock(return_value=([self.row], "b", False))
        deliver = Mock(side_effect=[RuntimeError("rejected"), {"inserted": 1}])
        source = pipeline.Source("directory", read, "CC BY 4.0")
        self.assertEqual(pipeline.handle_due_sources(self.db, [source], deliver), (1, 0))
        self.assertEqual(self.db.execute("SELECT cursor FROM jobs").fetchone()[0], "")
        self.db.execute("UPDATE jobs SET due=0")
        self.assertEqual(pipeline.handle_due_sources(self.db, [source], deliver), (1, 1))
        self.assertEqual(self.db.execute("SELECT cursor FROM jobs").fetchone()[0], "b")
        self.assertEqual(deliver.call_args_list[0].args[0], deliver.call_args_list[1].args[0])

    @patch.object(oss_crawler, "build_opener")
    def test_http_success_with_rejected_payload_raises(self, opener):
        opener.return_value.open.return_value = io.BytesIO(b'{"ok":false,"error":"source_not_active"}')
        with self.assertRaises(RuntimeError):
            oss_crawler.send("https://inkora.example.com", "not-a-production-key", "batch-1", [self.row])

    @patch.object(oss_crawler, "build_opener")
    def test_received_count_acknowledges_delivery(self, opener):
        opener.return_value.open.return_value = io.BytesIO(b'{"ok":true,"received":1,"inserted":1}')
        counts = oss_crawler.send("https://inkora.example.com", "not-a-production-key", "batch-1", [self.row])
        self.assertEqual(counts["inserted"], 1)
        request = opener.return_value.open.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(payload["source"], "oss_crawler")
        self.assertEqual(payload["leads"][0]["business_name"], self.row["business_name"])


if __name__ == "__main__":
    unittest.main()
