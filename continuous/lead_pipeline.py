"""Run lead sources and deliver batches to INKORA Desk."""
import argparse
import hashlib
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit

from collector import CITIES, fetch, osm
from providers import wikidata
from registry_sources import nyc_certified_businesses, quebec_hotels
from regional_source import regional_businesses
from uk_source import uk_businesses
from us_health_source import us_indiana_hospitals
from overture_source import OverturePlacesSource

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oss_crawler import ALLOWED, CITIES as BUSINESS_CITIES, send

Row = dict
Reader = Callable[[str], tuple[list[Row], str, bool]]
EXCLUDED_HOSTS = (
    "facebook.com", "fb.com", "fb.me", "instagram.com", "linkedin.com", "lnkd.in",
    "yelp.com", "yelp.ca", "yelp.co.uk", "yelp.com.au", "goo.gl", "linktr.ee",
)
PUBLIC_INBOX = re.compile(
    r"^(?:info|hello|contact|reception|office|enquiries|inquiries|appointments|"
    r"bookings|reservations|frontdesk|clinic|admin|support|sales|team)[a-z0-9._+-]*$",
    re.I,
)
EMAIL = re.compile(r"^([a-z0-9._%+-]{1,64})@([a-z0-9.-]+\.[a-z]{2,24})$", re.I)
DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


@dataclass(frozen=True)
class Source:
    name: str
    read: Reader
    license_note: str
    page_delay: int = 60
    refresh_delay: int = 86400


def allowed_host(host: str) -> bool:
    if not DOMAIN.fullmatch(host):
        return False
    if host.endswith((".local", ".internal", ".localhost", ".test", ".invalid", ".example")):
        return False
    if re.search(r"(?:^|\.)google\.[a-z.]+$", host):
        return False
    return not any(host == domain or host.endswith("." + domain) for domain in EXCLUDED_HOSTS)


def business_site(value: object) -> str:
    raw = str(value or "").strip()
    if not raw or len(raw) > 300 or any(char.isspace() for char in raw):
        return ""
    try:
        url = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (url.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if url.scheme not in ("https", "http") or url.username or url.password:
            return ""
        if url.port not in (None, 80, 443) or not allowed_host(host):
            return ""
        port = f":{url.port}" if url.port and url.port != {"http": 80, "https": 443}[url.scheme] else ""
        return urlunsplit((url.scheme, host + port, url.path, url.query, ""))
    except (ValueError, UnicodeError):
        return ""


def organization_email(value: object) -> str:
    email = str(value or "").strip().lower()
    match = EMAIL.fullmatch(email)
    return email if match and PUBLIC_INBOX.fullmatch(match[1]) and allowed_host(match[2]) else ""


def normalized(rows: Iterable[Row], source: Source) -> list[Row]:
    businesses = []
    for row in rows:
        name = str(row.get("business_name") or "").strip()
        country = str(row.get("country") or "").strip().upper()
        website = business_site(row.get("website"))
        email = organization_email(row.get("email"))
        if not name or country not in ALLOWED or not (website or email):
            continue
        signals = row.get("signals")
        lead = {
            "business_name": name[:160],
            "country": country,
            "website": website,
            "email": email,
            "score": 40 if email else 20,
            "signals": {
                **(signals if isinstance(signals, dict) else {}),
                "lead_finder": source.name,
                "source_license": source.license_note,
                "source_attribution": str(row.get("source_attribution") or source.license_note)[:300],
            },
        }
        for key, limit in {"city": 80, "region": 80, "industry": 80, "phone": 48,
                           "source_ref": 300, "timezone": 64}.items():
            value = str(row.get(key) or "").strip()
            if value:
                lead[key] = value[:limit]
        businesses.append(lead)
    return businesses


def configured_sources():
    osm_cities = [
        (country, city, (south + north) / 2, (west + east) / 2)
        for country, cities in BUSINESS_CITIES.items()
        for city, (south, west, north, east, _region, _timezone) in cities.items()
    ]
    sources = [
        Source("nyc-certified-businesses", lambda c: nyc_certified_businesses(c, fetch),
               "NYC Open Data, Small Business Services Certified Business List"),
        Source("quebec-accommodation", quebec_hotels,
               "Ministère du Tourisme du Québec, SIT Québec, CC BY 4.0"),
        Source("uk-cqc-directory", uk_businesses,
               "Care Quality Commission, Open Government Licence", refresh_delay=7 * 86400),
        Source("dine-ontario", regional_businesses,
               "Government of Ontario, Open Government Licence – Ontario", refresh_delay=7 * 86400),
        Source("indiana-hospitals", us_indiana_hospitals,
               "Indiana Geographic Information Office, Hospital Locations 2023 (HIFLD Open)",
               refresh_delay=7 * 86400),
        Source("openstreetmap", lambda c: osm(c, osm_cities),
               "© OpenStreetMap contributors, ODbL; https://www.openstreetmap.org/copyright"),
        Source("wikidata", lambda c: wikidata(c, CITIES, fetch), "Wikidata structured data, CC0-1.0"),
    ]
    overture = OverturePlacesSource.from_env()
    if overture is not None:
        sources.append(Source("overture-places", overture.fetch, "Overture Places; per-feature source terms",
                              page_delay=300, refresh_delay=7 * 86400))
    return sources


def open_state(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.execute("CREATE TABLE IF NOT EXISTS jobs (name TEXT PRIMARY KEY, cursor TEXT, due REAL)")
    return db


def handle_due_sources(db, sources, deliver, dry_run=False):
    attempted = succeeded = 0
    for source in sources:
        cursor, due = db.execute("SELECT cursor, due FROM jobs WHERE name=?", (source.name,)).fetchone() or ("", 0)
        if due > time.time():
            continue
        attempted += 1
        try:
            rows, next_cursor, cycle_done = source.read(cursor)
            leads = normalized(rows, source)
            now = datetime.now(timezone.utc).date().isoformat()
            page_id = hashlib.sha256(cursor.encode()).hexdigest()[:12]
            counts = deliver(f"{source.name}-{now}-{page_id}", leads) if leads and not dry_run else {}
            print(f"{source.name}: read={len(rows)} eligible={len(leads)} "
                  f"inserted={counts.get('inserted', 0)} updated={counts.get('updated', 0)} "
                  f"invalid={counts.get('invalid', 0)} suppressed={counts.get('suppressed', 0)}", flush=True)
            cursor = "" if cycle_done else next_cursor
            delay = source.refresh_delay if cycle_done else source.page_delay
            succeeded += 1
        except Exception as error:
            detail = f" HTTP {error.code}" if isinstance(error, HTTPError) else ""
            print(f"{source.name}: {type(error).__name__}{detail}; retry in 10 minutes", flush=True)
            delay = 600
        with db:
            db.execute("INSERT OR REPLACE INTO jobs VALUES (?, ?, ?)", (source.name, cursor, time.time() + delay))
    return attempted, succeeded


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and count listings without delivering them")
    args = parser.parse_args(argv)

    app = os.getenv("VERCEL_APP_URL", "").strip()
    secret = os.getenv("WEBHOOK_SECRET", "").strip()
    app_url = urlsplit(app)
    if not args.dry_run and (app_url.scheme != "https" or not app_url.hostname or app_url.username
                             or app_url.query or app_url.fragment or len(secret) < 16):
        parser.error("Configure the HTTPS INKORA app URL and webhook secret")

    sources = configured_sources()
    db = sqlite3.connect(":memory:") if args.dry_run else open_state(args.state)
    if args.dry_run:
        db.execute("CREATE TABLE jobs (name TEXT PRIMARY KEY, cursor TEXT, due REAL)")
    try:
        while True:
            attempted, succeeded = handle_due_sources(
                db, sources, lambda batch, leads: send(app, secret, batch, leads), args.dry_run,
            )
            if not args.watch:
                return int(attempted > 0 and succeeded == 0)
            due = min(
                (db.execute("SELECT due FROM jobs WHERE name=?", (source.name,)).fetchone() or (0,))[0]
                for source in sources
            )
            time.sleep(max(1, min(60, due - time.time())))
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
