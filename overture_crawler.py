"""Overture Maps lead finder: businesses from the Overture Maps Foundation's open "places" data (Meta, Microsoft,
Amazon and others; CDLA-Permissive-2.0), which holds many businesses that OpenStreetMap does not. It reads the public
GeoParquet files directly with DuckDB (no account, no key), keeps businesses of our industries that have a website,
and sends them to the app, which keeps one row per website or email (so anything the OSM crawler already found is a
duplicate and is merged, not added twice). The website email finder then looks for each one's published email.

Usage:  python overture_crawler.py --cities 12 --minutes 22
Environment: WEBHOOK_SECRET (required), VERCEL_APP_URL (optional), OVERTURE_RELEASE (optional, e.g. 2026-11-18.0).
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

# Match industry words against each available Overture category label.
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


def category_expressions(columns: dict[str, str]) -> tuple[str, str]:
    """Return DuckDB expressions over the active release's available category fields."""
    empty = "[]::VARCHAR[]"
    alternatives = []
    if "taxonomy" in columns:
        primary = "taxonomy.primary"
        for field in ("hierarchy", "alternates"):
            if re.search(r"\b" + field + r"\b", columns["taxonomy"]):
                alternatives.append(f"coalesce(taxonomy.{field}, {empty})")
        if "basic_category" in columns:
            primary = "coalesce(taxonomy.primary, basic_category)"
            alternatives.append("[basic_category]")
    elif "categories" in columns:
        primary = "categories.primary"
        if re.search(r"\balternate\b", columns["categories"]):
            alternatives.append(f"coalesce(categories.alternate, {empty})")
    elif "basic_category" in columns:
        primary = "basic_category"
    else:
        raise ValueError("no category column in this release")
    return primary, " || ".join(alternatives) or empty


def category_filter(primary: str, alternatives: str) -> str:
    words = sorted({key.strip("_") for keys in INDUSTRY_WORDS.values() for key in keys})
    pattern = "(^|_)(" + "|".join(re.escape(word) for word in words) + ")"
    return (
        f"regexp_matches(lower(coalesce({primary}, '')), '{pattern}')"
        f" OR len(list_filter({alternatives}, label -> regexp_matches(lower(label), '{pattern}'))) > 0"
    )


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
    try:
        cat_sql, alt_sql = category_expressions(cols)
    except ValueError as err:
        log(f"STOPPED: {err}")
        return 1
    email_sql = "emails[1]" if "emails" in cols else "NULL::VARCHAR"
    everything = [(cc, name) for cc in CITIES for name in CITIES[cc]]
    offset = args.offset if args.offset >= 0 else int(time.time() // 43200) * args.cities   # a new set every 12 hours
    picked = [everything[(offset + i) % len(everything)] for i in range(min(args.cities, len(everything)))]
    started, sent_total = time.time(), {"received": 0, "inserted": 0, "updated": 0}
    cat_filter = category_filter(cat_sql, alt_sql)
    completed_queries = 0
    failed_delivery = False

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
        completed_queries += 1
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
            failed_delivery = True
            log(f"{city}: could not send: {str(err)[:200]}")
    log(f"done: {json.dumps(sent_total)}")
    saved = sent_total["inserted"] + sent_total["updated"]
    if not completed_queries or (failed_delivery and not saved):
        log("STOPPED: no successful query or no acknowledged saves after a delivery failure")
        return 1
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            print(f"saved={saved}", file=output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
