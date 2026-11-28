"""Single-process cloud worker. Mount a persistent volume at /data."""
import csv
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from collector import CITIES, FIELDS, fetch, nyc, osm
from providers import wikidata

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oss_crawler import import_csv


def run():
    app = os.environ["VERCEL_APP_URL"].strip()
    secret = os.environ["WEBHOOK_SECRET"].strip()
    if not app.startswith("https://") or len(secret) < 16:
        raise ValueError("Configure the HTTPS app URL and webhook secret")
    db = sqlite3.connect("/data/progress.sqlite")
    db.execute("CREATE TABLE IF NOT EXISTS jobs (name TEXT PRIMARY KEY, cursor TEXT, due REAL)")
    readers = {"nyc": nyc, "osm": osm, "wikidata": lambda cursor: wikidata(cursor, CITIES, fetch)}
    while True:
        for name, read in readers.items():
            cursor, due = db.execute("SELECT cursor,due FROM jobs WHERE name=?", (name,)).fetchone() or ("", 0)
            if due > time.time():
                continue
            try:
                rows, next_cursor, finished = read(cursor)
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="") as batch:
                    writer = csv.DictWriter(batch, fieldnames=FIELDS + ["source_refs"], extrasaction="ignore")
                    writer.writeheader()
                    for row in rows:
                        writer.writerow(dict(row, source_refs=row.get("source_ref", "")))
                    batch.flush()
                    if import_csv(batch.name, app, secret, False):
                        raise RuntimeError("Delivery failed")
                cursor = next_cursor
                delay = 86400 if finished else 60
            except Exception as err:
                print(name, type(err).__name__, "retry in 10 minutes", flush=True)
                delay = 600
            with db:
                db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?,?)", (name, cursor, time.time()+delay))
        due = db.execute("SELECT MIN(due) FROM jobs").fetchone()[0]
        time.sleep(max(1, min(60, due-time.time())))


if __name__ == "__main__":
    run()
