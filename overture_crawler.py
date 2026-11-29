"""Overture Maps lead finder: businesses from the Overture Maps Foundation's open "places" data (Meta, Microsoft,
Amazon and others; CDLA-Permissive-2.0), which holds many businesses that OpenStreetMap does not. It reads the public
GeoParquet files directly with DuckDB (no account, no key), keeps businesses of our industries that have a website,
and sends them to the app, which keeps one row per website or email (so anything the OSM crawler already found is a
duplicate and is merged, not added twice). The website email finder then looks for each one's published email.

Usage:  python overture_crawler.py --cities 12 --minutes 22
Environment: WEBHOOK_SECRET (required), VERCEL_APP_URL (optional), OVERTURE_RELEASE (optional, e.g. 2026-11-19.0).
Licence: All rights reserved (see LICENSE). Not for use outside Inkora Desk without written permission.
Data: Overture Maps places, CDLA-Permissive-2.0 (https://docs.overturemaps.org/attribution).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlparse

import duckdb

from oss_crawler import APP_DEFAULT, CITIES, log, send

# Overture category names contain these words (checked against categories.primary and alternates)
INDUSTRY_WORDS = {
    "dental": ["dentist", "dental", "orthodont"],
    "salon": ["hair_salon", "beauty_salon", "nail_salon", "barber"],
    "veterinary": ["veterinar", "animal_hospital"],
    "law": ["lawyer", "law_firm", "attorney", "legal_services"],
    "medical": ["doctor", "medical_center", "family_practice", "clinic", "pediatric", "dermatolog"],
    "medspa": ["med_spa", "medical_spa", "aesthetic"],
    "physio": ["physical_therap", "chiropract", "physiotherap"],
    "plumber": ["plumb"],
    "hvac": ["hvac", "heating", "air_conditioning"],
    "roofing": ["roof"],
    "electrician": ["electrician", "electrical_"],
    "auto": ["auto_repair", "automotive_repair", "car_repair", "auto_body", "tire"],
    "realestate": ["real_estate"],
    "accounting": ["accountant", "accounting", "bookkeep", "tax_"],
    "hotel": ["hotel", "motel", "bed_and_breakfast", "inn"],
    "spa": ["day_spa", "spas", "massage"],
}
BUCKET = "s3://overturemaps-us-west-2/release"


def latest_release() -> str:
    pinned = (os.getenv("OVERTURE_RELEASE") or "").strip()
    if pinned:
        return pinned
    out = subprocess.run(["aws", "s3", "ls", BUCKET + "/", "--no-sign-request"], capture_output=True, text=True, timeout=60)
    releases = sorted(re.findall(r"PRE (\d{4}-\d{2}-\d{2}\.\d+)/", out.stdout))
    if not releases:
        raise RuntimeError("could not list Overture releases: " + (out.stderr or out.stdout)[:300])
    return releases[-1]


def industry_of(cat: str, alts: list[str]) -> str | None:
    # the primary category decides; a word must start a part of the name ("tire_shop" yes, "retirement_home" no)
    for words in [(cat or "").lower()] + [(a or "").lower() for a in (alts or [])]:
        for ind, keys in INDUSTRY_WORDS.items():
            if any(re.search(r"(^|_)" + re.escape(k.strip("_")), words) for k in keys):
                return ind
    return None


def domain_of(url: str) -> str:
    host = (urlparse(url if "://" in url else "https://" + url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cities", type=int, default=12, help="cities per run (a new set every run)")
    ap.add_argument("--minutes", type=float, default=22, help="stop starting new cities after this many minutes")
    ap.add_argument("--offset", type=int, default=-1)
    ap.add_argument("--per-city", type=int, default=170, help="most businesses sent per city (best first: with an email, then a phone)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    secret = (os.getenv("WEBHOOK_SECRET") or "").strip()
    app = (os.getenv("VERCEL_APP_URL") or APP_DEFAULT).strip()
    if not secret and not args.dry_run:
        log("WEBHOOK_SECRET is missing")
        return 1

    release = latest_release()
    src = f"{BUCKET}/{release}/theme=places/type=place/*"
    log(f"Overture release {release}")
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2'; SET threads=8;")

    # The category columns changed between releases (categories -> taxonomy / basic_category); use what this one has.
    cols = {r[0]: r[1] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{src}', hive_partitioning=1) LIMIT 1").fetchall()}
    log("columns: " + ", ".join(f"{k}" for k in cols))
    if "categories" in cols:
        cat_sql, alt_sql = "categories.primary", "categories.alternate"
    elif "taxonomy" in cols:
        cat_sql = "taxonomy.primary"
        alt_sql = "taxonomy.hierarchy" if "hierarchy" in cols["taxonomy"] else ("taxonomy.alternates" if "alternates" in cols["taxonomy"] else "[]::VARCHAR[]")
        log("taxonomy: " + cols["taxonomy"][:300])
    elif "basic_category" in cols:
        cat_sql, alt_sql = "basic_category", "[]::VARCHAR[]"
    else:
        log("STOPPED: no category column in this release")
        return 1
    email_sql = "emails[1]" if "emails" in cols else "NULL::VARCHAR"
    if "basic_category" in cols and "categories" not in cols:
        cat_sql = f"coalesce({cat_sql}, basic_category)"
    everything = [(cc, name) for cc in CITIES for name in CITIES[cc]]
    offset = args.offset if args.offset >= 0 else int(time.time() // 43200) * args.cities   # a new set every 12 hours
    picked = [everything[(offset + i) % len(everything)] for i in range(min(args.cities, len(everything)))]
    started, sent_total = time.time(), {"received": 0, "inserted": 0, "updated": 0}
    likes = sorted({k.strip("_") for keys in INDUSTRY_WORDS.values() for k in keys})
    cat_filter = "regexp_matches(lower(coalesce(" + cat_sql + ", '')), '(^|_)(" + "|".join(re.escape(k) for k in likes) + ")')"

    for cc, city in picked:
        if (time.time() - started) / 60 > args.minutes:
            log(f"time budget of {args.minutes} minutes reached")
            break
        south, west, north, east, region, tz = CITIES[cc][city]
        t0 = time.time()
        try:
            rows = con.execute(f"""
              SELECT names.primary AS name, {cat_sql} AS cat, {alt_sql} AS alts,
                     websites[1] AS website, phones[1] AS phone, addresses[1].locality AS locality, addresses[1].country AS country,
                     {email_sql} AS email
                FROM read_parquet('{src}', hive_partitioning=1)
               WHERE bbox.xmin BETWEEN {west} AND {east} AND bbox.ymin BETWEEN {south} AND {north}
                 AND websites IS NOT NULL AND len(websites) > 0 AND confidence >= 0.5
                 AND ({cat_filter})
               ORDER BY ({email_sql}) IS NOT NULL DESC, phones IS NOT NULL DESC, confidence DESC
               LIMIT {args.per_city * 3}
            """).fetchall()
        except Exception as err:
            log(f"{city}: query failed: {str(err)[:200]}")
            continue
        leads, seen = [], set()
        for name, cat, alts, website, phone, locality, country, email in rows:
            if len(leads) >= args.per_city:
                break
            ind = industry_of(cat, alts or [])
            dom = domain_of(website or "")
            if not ind or not dom or dom in seen or "." not in dom:
                continue
            if re.search(r"(facebook|instagram|yelp|google|linktr\.ee|wix\.com/|square\.site|business\.site)", dom):
                continue                                   # a social or listing page is not the business's own site
            seen.add(dom)
            leads.append({"business_name": (name or "")[:200], "website": website if "://" in website else "https://" + website,
                          "phone": phone, "country": (country or cc).upper(), "region": region, "city": locality or city,
                          "timezone": tz, "industry": ind, "score": 55 if email else 35, "signals": {"source": "overture_maps"},
                          **({"email": email.strip().lower()} if email and "@" in email else {}),
                          "source_ref": "overture:" + dom})
        took = time.time() - t0
        if args.dry_run or not leads:
            log(f"{city} ({cc}): {len(rows)} places, {len(leads)} with their own website ({took:.0f}s)")
            continue
        try:
            got = send(app, secret, f"overture-{release}-{cc}-{city}", leads, source="overture_maps")
            for k in sent_total:
                sent_total[k] += int(got.get(k) or 0)
            log(f"{city} ({cc}): {len(leads)} businesses sent ({took:.0f}s): {json.dumps(got)}")
        except Exception as err:
            log(f"{city}: could not send: {str(err)[:200]}")
    log(f"done: {json.dumps(sent_total)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
