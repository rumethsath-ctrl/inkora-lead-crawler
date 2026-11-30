"""Run against DuckDB, with synthetic places and no external requests."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import duckdb

# Do not import the regular HTTP crawler or use its network calls in these tests.
_crawler = SimpleNamespace(APP_DEFAULT="https://inkora-test.invalid", CITIES={}, log=lambda *_: None, send=mock.Mock())
with mock.patch.dict(sys.modules, {"oss_crawler": _crawler}):
    import overture_crawler as finder


class CategoriesTest(unittest.TestCase):
    def test_modern_query_searches_every_label(self):
        db = duckdb.connect()
        self.addCleanup(db.close)
        db.execute("""
            CREATE TABLE modern (id VARCHAR, taxonomy STRUCT("primary" VARCHAR, hierarchy VARCHAR[], alternates VARCHAR[]), basic_category VARCHAR)
        """)
        db.execute("""
            INSERT INTO modern VALUES
            ('primary', {'primary': 'dentist', 'hierarchy': NULL, 'alternates': NULL}, NULL),
            ('hierarchy', {'primary': 'specialist', 'hierarchy': ['dental_clinic'], 'alternates': NULL}, NULL),
            ('alternate', {'primary': 'unclassified', 'hierarchy': ['shopping'], 'alternates': ['hvac_repair']}, NULL),
            ('basic', {'primary': 'unclassified', 'hierarchy': [], 'alternates': []}, 'plumbing'),
            ('fallback', NULL, 'hair_salon'),
            ('unknown', NULL, NULL),
            ('different', {'primary': 'retirement_home', 'hierarchy': [], 'alternates': [NULL]}, 'shopping')
        """)
        cols = dict((r[0], r[1]) for r in db.execute("DESCRIBE modern").fetchall())
        primary, alternatives = finder.category_expressions(cols)
        rows = db.execute(f"SELECT id, {primary}, {alternatives} FROM modern WHERE {finder.category_filter(primary, alternatives)}").fetchall()
        self.assertEqual({row[0]: finder.industry_of(row[1], row[2]) for row in rows}, {
            "primary": "dental", "hierarchy": "dental", "alternate": "hvac", "basic": "plumber", "fallback": "salon",
        })

    def test_legacy_query_and_partial_modern_schema(self):
        db = duckdb.connect()
        self.addCleanup(db.close)
        for table, field_type, data, expected in [
            ("previous", 'categories STRUCT("primary" VARCHAR, alternate VARCHAR[])',
             "{'primary': 'other', 'alternate': ['hair_salon']}", "salon"),
            ("partial", 'taxonomy STRUCT("primary" VARCHAR, alternates VARCHAR[])',
             "{'primary': 'other', 'alternates': ['law_firm']}", "law"),
            ("basic", "basic_category VARCHAR", "'plumbing'", "plumber"),
        ]:
            with self.subTest(table=table):
                db.execute(f"CREATE TABLE {table} ({field_type})")
                db.execute(f"INSERT INTO {table} VALUES ({data})")
                expressions = finder.category_expressions(dict((r[0], r[1]) for r in db.execute(f"DESCRIBE {table}").fetchall()))
                primary, alternatives = expressions
                row = db.execute(f"SELECT {primary}, {alternatives} FROM {table} WHERE {finder.category_filter(*expressions)}").fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(finder.industry_of(*row), expected)
        with self.assertRaises(ValueError):
            finder.category_expressions({"name": "VARCHAR"})


class WorkflowHandoffTest(unittest.TestCase):
    def call_runner(self, *, results=None, query_error=None, delivery_error=None, dry=False):
        with tempfile.TemporaryDirectory() as output:
            path = Path(output) / "outputs"
            connection = mock.Mock()
            schema = mock.Mock()
            schema.fetchall.return_value = [("basic_category", "VARCHAR")]
            city = mock.Mock()
            city.fetchall.side_effect = query_error
            city.fetchall.return_value = results or []
            connection.execute.side_effect = [None, schema, city]
            sender = mock.Mock(
                return_value={"received": 1, "inserted": 0, "updated": 1}, side_effect=delivery_error,
            )
            args = ["overture_crawler.py", "--cities", "1", "--offset", "0"]
            if dry:
                args.append("--dry-run")
            with mock.patch.dict(os.environ, {"WEBHOOK_SECRET": "synthetic-secret", "GITHUB_OUTPUT": str(path)}, clear=True), \
                    mock.patch.object(sys, "argv", args), mock.patch.object(finder, "send", sender), \
                    mock.patch.object(finder, "CITIES", {"US": {"Test town": (0, 0, 1, 1, "ST", "UTC")}}), \
                    mock.patch.object(finder, "latest_release", return_value="2026-11-18.0"), \
                    mock.patch.object(finder.duckdb, "connect", return_value=connection):
                status = finder.main()
            return status, path.read_text() if path.exists() else None, sender.call_count

    def test_handoff_needs_an_acknowledged_compatible_record(self):
        record = [("Company", "plumber", [], "https://company.invalid", None, "Test town", "US", None)]
        self.assertEqual(self.call_runner(results=record), (0, "saved=1\n", 1))
        self.assertEqual(self.call_runner(results=record, dry=True), (0, "saved=0\n", 0))
        self.assertEqual(self.call_runner(), (0, "saved=0\n", 0))
        self.assertEqual(self.call_runner(query_error=RuntimeError("schema incompatible")), (1, None, 0))
        self.assertEqual(self.call_runner(results=record, delivery_error=RuntimeError("intake unavailable")), (1, None, 1))


if __name__ == "__main__":
    unittest.main()
