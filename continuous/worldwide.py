"""Collect global business listings into the separate INKORA research queue."""
import argparse
import json
import os
import re
import sys
import time
from itertools import chain
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from additional_regions_source import additional_region_leads
from americas_source import americas_leads
from asia_source import asia_leads
from australia_source import australia_leads
from datatourisme_source import datatourisme_leads
from extended_regions import extended_regions
from finland_company_source import finland_company_leads
from france_rge_source import france_rge_leads
from france_source import france_leads
from germany_source import germany_hospital_leads
from germanic_source import germanic_leads
from ireland_tourism_source import ireland_tourism_leads
from netherlands_education_source import netherlands_education_leads
from new_zealand_source import new_zealand_leads
from norway_source import norway_leads
from ny_health_source import ny_health_leads
from overture_source import (ADDITIONAL_INDUSTRY_CATEGORIES, COMMERCIAL_CATEGORIES, Area,
                             OverturePlacesSource, OvertureQueryError)
from peru_hospitality_source import peru_hospitality_leads
from portugal_rnet_source import portugal_rnet_leads
from ror_source import ror_leads
from singapore_childcare_source import singapore_childcare_leads
from south_tyrol_food_source import south_tyrol_food_leads
from taiwan_food_source import taiwan_food_leads
from uk_food_source import uk_food_leads
from wikidata_source import wikidata_leads
from world_regions import world_regions
from official_world_source import ted_award_winners

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oss_crawler import ALLOWED, RejectLeadRedirects

PRIORITY = ("LK", "IN", "SG", "DE", "ZA", "JP", "FR", "NL", "NZ", "BR")
RESTAURANT_SOURCE = "restaurant-overture"
COMMERCIAL_SOURCE = "commercial-overture"
LEAD_FIELDS = ("business_name", "country", "city", "region", "industry", "website", "phone", "source_ref", "signals",
               "source_record_id", "address", "postcode", "contact_status")
RETAINED_FOOD_SOURCE = "uk-fsa-food-businesses"
REGISTRIES = (
    ("ted", "ted-procurement", "TED awards", ted_award_winners, 1),
    ("acnc", "australia-acnc", "Australia ACNC", australia_leads, 7),
    ("taiwan", "taiwan-tourism", "Taiwan Tourism", asia_leads, 14),
    ("south_tyrol", "south-tyrol-lts", "Italy South Tyrol", germanic_leads, 14),
    ("nz_charities", "new-zealand-charities", "New Zealand Charities", new_zealand_leads, 7),
    ("de_hospitals", "germany-hospital-directory", "Germany Hospital Directory", germany_hospital_leads, 90),
    ("mx_denue", "mexico-inegi-denue", "Mexico DENUE", americas_leads, 60),
    ("wikidata", "wikidata-business-websites", "Wikidata", wikidata_leads, 14),
    ("ror", "ror-research-organizations", "Research Organization Registry", ror_leads, 30),
    ("france_education", "fr-education-directory", "France Education Directory", france_leads, 14),
    ("norway_business", "no-brreg-companies", "Norway Brønnøysund Register", norway_leads, 14),
    ("valencia_tourism", "valencia-tourism", "Spain Valencia Tourism", additional_region_leads, 30),
    ("singapore_childcare", "sg-ecda-centres", "Singapore ECDA Centres", singapore_childcare_leads, 7),
    ("finland_prh", "fi-prh-companies", "Finland PRH Trade Register", finland_company_leads, 14),
    ("france_datatourisme", "fr-datatourisme", "France DATAtourisme", datatourisme_leads, 14),
    ("netherlands_education", "nl-duo-schools", "Netherlands DUO School Directory", netherlands_education_leads, 30),
    ("peru_hospitality", "pe-mincetur-hospitality", "Peru MINCETUR Hospitality", peru_hospitality_leads, 30),
    ("ireland_tourism", "ie-failte-ireland", "Ireland Fáilte Tourism", ireland_tourism_leads, 14),
    ("taiwan_restaurants", "taiwan-tourism-restaurants", "Taiwan Tourism Restaurants", taiwan_food_leads, 7),
    ("south_tyrol_restaurants", "south-tyrol-restaurants", "South Tyrol Restaurants", south_tyrol_food_leads, 7),
    ("uk_fsa_restaurants", RETAINED_FOOD_SOURCE, "UK FSA Restaurants and Takeaways", uk_food_leads, 7),
    ("france_rge", "fr-ademe-rge", "France ADEME RGE HVAC register", france_rge_leads, 7),
    ("ny_health", "us-ny-health-hfis", "New York State Health Facilities Information System", ny_health_leads, 14),
    ("portugal_rnet", "pt-turismo-rnet", "Turismo de Portugal lodging register", portugal_rnet_leads, 14),
)


def areas():
    available = [Area(*region) for region in world_regions(exclude=ALLOWED)]
    first = {code: next((area for area in available if area.country == code), None) for code in PRIORITY}
    prioritized = [area for area in first.values() if area is not None]
    return tuple(prioritized + [area for area in available if area not in prioritized])


def research_areas():
    """Keep every distinct baseline and extended footprint, including intake markets."""
    unique = {}
    for region in chain(world_regions(), extended_regions()):
        area = Area(*region)
        unique.setdefault((area.country, area.bbox), area)
    return tuple(unique.values())


def resume(path):
    if not path.exists():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("Invalid research progress file")
    return state


def checkpoint(state, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
    temporary.replace(path)


def coverage_key(source_name, area):
    """A non-contact key for an attempted geographical source page."""
    country = str(getattr(area, "country", "")).upper()
    city = str(getattr(area, "city", "")).strip() or "(unknown)"
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ValueError("Coverage area is missing a valid country")
    return f"{source_name}:{country}:{city[:80]}"


def record_coverage(state, source_name, area, status, rows=0, saved=None):
    """Persist bounded coverage evidence without storing lead or contact data.

    A later retry replaces the outcome for the same source/city, while retaining
    its attempt count. This makes geographic progress observable without
    implying that a city (or country) is exhaustively covered.
    """
    if status not in {"saved", "empty", "retry"} or type(rows) is not int or rows < 0:
        raise ValueError("Invalid coverage event")
    if saved is not None and (type(saved) is not int or not 0 <= saved <= rows):
        raise ValueError("Invalid coverage save count")
    key = coverage_key(source_name, area)
    country = str(getattr(area, "country", "")).upper()
    city = str(getattr(area, "city", "")).strip() or "(unknown)"
    coverage = state.setdefault("coverage", {})
    prior = coverage.get(key, {})
    attempts = prior.get("attempts", 0)
    coverage[key] = {
        "source": source_name, "country": country, "city": city,
        "status": status, "rows": rows, "saved": saved,
        "attempts": attempts + 1, "checked_at": int(time.time()),
    }


def coverage_summary(state, source_name):
    entries = [entry for entry in state.get("coverage", {}).values()
               if isinstance(entry, dict) and entry.get("source") == source_name]
    countries = {entry.get("country") for entry in entries if isinstance(entry.get("country"), str)}
    status = {name: sum(entry.get("status") == name for entry in entries)
              for name in ("saved", "empty", "retry")}
    return {"areas": len(entries), "countries": len(countries), **status}


def retained_food_listing(source, row):
    """Only the explicitly supported official register may omit its website."""
    identifier = row.get("source_record_id")
    return (source == RETAINED_FOOD_SOURCE and row.get("country") == "GB"
            and row.get("website") in (None, "") and row.get("contact_status") == "website_needed"
            and row.get("industry") == "Restaurants & Cafés" and isinstance(identifier, str)
            and re.fullmatch(r"[1-9][0-9]{0,11}", identifier) is not None
            and row.get("source_ref") == "https://api.ratings.food.gov.uk/Establishments/" + identifier)


def publish(app, secret, source, rows):
    rows = [{key: row[key] for key in LEAD_FIELDS if row.get(key)} for row in rows
            if row.get("website") or retained_food_listing(source, row)]
    counts = {"received": 0, "saved": 0, "inserted": 0, "updated": 0}
    opener = build_opener(RejectLeadRedirects())
    for start in range(0, len(rows), 250):
        part = rows[start:start + 250]
        body = json.dumps({"source": source, "leads": part}, ensure_ascii=False).encode("utf-8")
        req = Request(app + "/api/agency/research-leads", data=body, method="POST",
                      headers={"Content-Type": "application/json", "X-Inkora-Secret": secret})
        with opener.open(req, timeout=40) as res:
            result = json.load(res)
        if not isinstance(result, dict) or result.get("ok") is not True or result.get("received") != len(part):
            raise RuntimeError("INKORA research intake did not acknowledge the batch")
        saved = result.get("saved")
        inserted = result.get("inserted")
        updated = result.get("updated")
        if type(saved) is not int or not 0 <= saved <= len(part):
            raise RuntimeError("INKORA research intake returned an invalid saved count")
        if inserted is not None or updated is not None:
            if (type(inserted) is not int or type(updated) is not int
                    or inserted < 0 or updated < 0 or inserted + updated != saved):
                raise RuntimeError("INKORA research intake returned inconsistent delivery counts")
        expected_website_needed = len({row["source_record_id"] for row in part
                                      if retained_food_listing(source, row)})
        if expected_website_needed and (type(result.get("website_needed")) is not int
                                        or result["website_needed"] != expected_website_needed
                                        or saved < expected_website_needed):
            # An older intake can return HTTP 200 while discarding these rows.
            # Keep this source cursor until the app confirms the new contract.
            raise RuntimeError("INKORA did not confirm all website-needed registry listings")
        counts["received"] += len(part)
        counts["saved"] += saved
        for key, count in (("inserted", inserted), ("updated", updated)):
            counts[key] = None if counts[key] is None or count is None else counts[key] + count
        if "website_needed" in result:
            website_needed = result["website_needed"]
            if type(website_needed) is not int or not 0 <= website_needed <= saved:
                raise RuntimeError("INKORA research intake returned an invalid website-needed count")
            if website_needed:
                print(f"Website-needed research: retained={website_needed}; no email discovery queued", flush=True)
        enrichment = result.get("contact_enrichment")
        if isinstance(enrichment, dict):
            summary = []
            for key in ("queued", "existing", "deferred", "failed"):
                value = enrichment.get(key)
                summary.append(f"{key}={value if type(value) is int and value >= 0 else 'unknown'}")
            for key in ("backlog_retained", "backlog_manifests"):
                if key in enrichment:
                    value = enrichment.get(key)
                    summary.append(f"{key}={value if type(value) is int and value >= 0 else 'unknown'}")
            status = enrichment.get("status")
            summary.append(f"status={status if status in ('ready', 'partial', 'unavailable') else 'unknown'}")
            print("Restaurant enrichment queue: " + " ".join(summary), flush=True)
    return counts


def error_tag(error):
    if isinstance(error, OvertureQueryError):
        return str(error)
    return f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__


def delivery_summary(counts):
    new = counts.get("inserted")
    updated = counts.get("updated")
    return (f"saved={counts['saved']} new={new if new is not None else 'unknown'}"
            f" updated={updated if updated is not None else 'unknown'}")


def sharded_source(state, key, regions, shard, shard_count, **options):
    regions = tuple(regions)
    region_slice = regions[shard::shard_count]
    source = OverturePlacesSource(areas=region_slice, **options)
    legacy = state.get(key, {})
    if shard_count == 1 or not legacy or legacy.get("queue") == source.queue_id:
        return source
    previous = OverturePlacesSource(areas=regions, **options)
    if legacy.get("queue") != previous.queue_id:
        return source

    def belongs(index):
        return 0 <= index < len(regions) and index % shard_count == shard

    local_done = sorted(index // shard_count for index in legacy.get("done", []) if belongs(index))
    local_next = (legacy.get("next", 0) + shard_count - 1 - shard) // shard_count % len(region_slice)
    local_positions = {
        str(int(index) // shard_count): cursor
        for index, cursor in legacy.get("positions", {}).items() if belongs(int(index))
    }
    state[key] = {
        "queue": source.queue_id,
        "next": local_next,
        "positions": local_positions,
        "done": local_done,
        "due": legacy.get("due", 0) if len(local_done) == len(region_slice) else 0,
    }
    return source


def restaurant_source(state, shard, shard_count):
    return sharded_source(
        state, "restaurant_places", research_areas(), shard, shard_count,
        categories=ADDITIONAL_INDUSTRY_CATEGORIES["Restaurants & Cafés"],
        page_size=100, timeout=50, use_index=True,
    )


def commercial_source(state, shard, shard_count):
    return sharded_source(
        state, "commercial_places", research_areas(), shard, shard_count,
        categories=COMMERCIAL_CATEGORIES, page_size=100, timeout=50, use_index=True,
    )


def verify_saved(app, secret):
    opener = build_opener(RejectLeadRedirects())
    endpoint = app + "/api/agency/research-leads"
    headers = {"X-Inkora-Secret": secret}
    for country in ("", "LK", "GB", "AU", "TW", "IT", "NZ", "DE", "MX", "IN", "BR", "ZA", "FR", "NO", "ES", "SG", "FI"):
        cursor = None
        seen = set()
        sources = set()
        for _ in range(2 if country == "LK" else 1):
            query = {"country": country}
            if cursor:
                query["before"] = cursor
            req = Request(endpoint + "?" + urlencode(query), headers=headers)
            with opener.open(req, timeout=40) as res:
                data = json.load(res)
            if data.get("ok") is not True or not isinstance(data.get("leads"), list):
                raise RuntimeError("INKORA did not return its saved research page")
            for row in data["leads"]:
                has_identity = row.get("website") or retained_food_listing(row.get("source_name"), row)
                if not has_identity or (country and row.get("country") != country) or row["id"] in seen:
                    raise RuntimeError("INKORA returned an invalid or duplicate listing")
                seen.add(row["id"])
                if isinstance(row.get("source_name"), str):
                    sources.add(row["source_name"])
            cursor = data.get("next")
            if not cursor:
                break
        print(f"INKORA readback {country or 'worldwide'}: {len(seen)} saved listings verified"
              f" — {', '.join(sorted(sources))}", flush=True)
        if not country and not seen:
            raise RuntimeError("The research page is still empty")


def places(state, source, runs, deliver, persist, key="places", label="Overture",
           source_name="worldwide-overture"):
    world = state.get(key, {})
    if world.get("queue") != source.queue_id:
        world = {"queue": source.queue_id, "next": 0, "positions": {}, "done": []}
    state[key] = world
    now = time.time()
    if world.get("due", 0) > now:
        return 0, 0
    if len(world["done"]) >= len(source.areas):
        world.update(next=0, positions={}, done=[], retry={}, due=0)
    done = set(world["done"])
    retry = world.setdefault("retry", {})
    due_retries = sorted(((due, int(idx)) for idx, due in retry.items() if due <= now))
    priority = ((True, idx) for _, idx in due_retries[:max(1, runs // 3)])
    start = world["next"]
    upcoming = ((False, (start + offset) % len(source.areas)) for offset in range(len(source.areas)))
    visited = set()
    attempted = succeeded = 0
    for retried, idx in chain(priority, upcoming):
        if not retried:
            world["next"] = (idx + 1) % len(source.areas)
        if idx in done or idx in visited or retry.get(str(idx), 0) > now:
            continue
        visited.add(idx)
        attempted += 1
        area = source.areas[idx]
        position = world["positions"].get(str(idx), "")
        try:
            seed = json.dumps((source.queue_id, idx, position))
            rows, after, _ = source.fetch(seed)
            counts = deliver(source_name, rows)
            record_coverage(state, source_name, area, "saved" if counts.get("saved", 0) else "empty",
                            len(rows), counts.get("saved"))
            next_page = json.loads(after) if after else None
            if next_page and next_page[1] == idx:
                world["positions"][str(idx)] = next_page[2]
            else:
                world["positions"].pop(str(idx), None)
                done.add(idx)
                world["done"] = sorted(done)
            retry.pop(str(idx), None)
            print(f"{label} {area.country}: checked={len(rows)} {delivery_summary(counts)}", flush=True)
            succeeded += 1
        except Exception as error:
            print(f"{label} {area.country}: {error_tag(error)}; region remains queued", flush=True)
            retry[str(idx)] = time.time() + 600
            record_coverage(state, source_name, area, "retry")
        if len(done) == len(source.areas):
            world["due"] = time.time() + 7 * 86400
        persist(state)
        if attempted >= runs:
            break
    return attempted, succeeded


def registry_pages(state, deliver, persist):
    attempted = succeeded = 0
    for key, source, label, fetch, refresh_days in REGISTRIES:
        job = state.setdefault(key, {"cursor": "", "due": 0})
        if job["due"] > time.time():
            continue
        attempted += 1
        try:
            rows, cursor, done = fetch(job["cursor"])
            if not done and (not cursor or cursor == job["cursor"]):
                raise RuntimeError("Registry cursor did not advance")
            counts = deliver(source, rows)
            job.update(cursor="" if done else cursor,
                       due=time.time() + refresh_days * 86400 if done else 0)
            print(f"{label}: checked={len(rows)} {delivery_summary(counts)}", flush=True)
            succeeded += 1
        except Exception as error:
            print(f"{label}: {error_tag(error)}; registry page remains queued", flush=True)
            job["due"] = time.time() + 600
        persist(state)
    return attempted, succeeded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--areas", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--extended-areas", type=int, choices=range(0, 13), default=2)
    parser.add_argument("--industry-areas", type=int, choices=range(0, 5), default=0)
    parser.add_argument("--restaurant-areas", type=int, choices=range(0, 5), default=0,
                        help="Restaurant-only pages per shard, with independent saved positions")
    parser.add_argument("--commercial-areas", type=int, choices=range(0, 5), default=0,
                        help="Broad commercial pages per shard, with independent saved positions")
    parser.add_argument("--shard", type=int, choices=range(8), default=0)
    parser.add_argument("--shards", type=int, choices=range(1, 9), default=1)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--probe", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if args.shard >= args.shards:
        parser.error("--shard must be less than --shards")
    app = os.environ.get("VERCEL_APP_URL", "").strip().rstrip("/")
    secret = os.environ.get("WEBHOOK_SECRET", "").strip()
    url = urlsplit(app)
    if not args.dry_run and (url.scheme != "https" or not url.hostname or url.username
                             or url.query or url.fragment or len(secret) < 16):
        parser.error("Configure the INKORA HTTPS app URL and webhook secret")
    if args.verify:
        try:
            verify_saved(app, secret)
            return 0
        except Exception as error:
            print(f"INKORA readback: {error_tag(error)}", flush=True)
            return 1
    if args.probe:
        body = json.dumps({"source": "research-probe", "leads": []}).encode()
        req = Request(app + "/api/agency/research-leads", data=body, method="POST",
                      headers={"Content-Type": "application/json", "X-Inkora-Secret": secret})
        try:
            with build_opener(RejectLeadRedirects()).open(req, timeout=30) as res:
                result = json.load(res)
            if result.get("ok") is True and result.get("received") == 0:
                print("INKORA research storage is ready", flush=True)
                return 0
            print("INKORA research storage did not acknowledge the readiness check", flush=True)
        except Exception as error:
            detail = ""
            if isinstance(error, HTTPError) and error.code == 503 and error.fp is not None:
                try:
                    diagnostic = json.loads(error.read(1024))
                    if isinstance(diagnostic, dict):
                        reason = diagnostic.get("storage_reason")
                        status = diagnostic.get("storage_status")
                        if reason in ("config_missing", "config_invalid", "bucket_lookup", "bucket_create",
                                      "bucket_public", "bucket_invalid", "storage_transport"):
                            detail = f" ({reason}"
                            if type(status) is int and 400 <= status <= 599:
                                detail += f", status={status}"
                            detail += ")"
                except (OSError, ValueError):
                    pass
            print(f"INKORA research storage readiness: {error_tag(error)}{detail}", flush=True)
        return 1
    state = {} if args.dry_run else resume(args.state)
    source = sharded_source(state, "places", areas(), args.shard, args.shards,
                            page_size=100, timeout=65, use_index=True)
    extra_areas = tuple(Area(*region) for region in extended_regions())
    extra_source = sharded_source(state, "expanded_places", extra_areas,
                                  args.shard, args.shards, page_size=100, timeout=50, use_index=True)
    totals = {"received": 0, "saved": 0, "inserted": 0, "updated": 0}
    restaurant_totals = dict(totals)
    commercial_totals = dict(totals)
    per_source = {RESTAURANT_SOURCE: restaurant_totals, COMMERCIAL_SOURCE: commercial_totals}

    def deliver(name, rows):
        if args.dry_run:
            if name == COMMERCIAL_SOURCE:
                commercial_totals["received"] += len(rows)
            return {"saved": 0, "inserted": 0, "updated": 0}
        counts = publish(app, secret, name, rows)
        targets = (totals, per_source[name]) if name in per_source else (totals,)
        for target in targets:
            for key, value in counts.items():
                target[key] = None if target[key] is None or value is None else target[key] + value
        return counts

    def persist(current):
        if not args.dry_run:
            checkpoint(current, args.state)

    print(f"World queue: shard {args.shard + 1}/{args.shards}, {len(source.areas)} areas across "
          f"{len({item.country for item in source.areas})} markets", flush=True)
    print(f"Expanded queue: {len(extra_source.areas)} additional city areas across "
          f"{len({item.country for item in extra_source.areas})} markets", flush=True)
    results = []
    if args.shard == 0:
        results.append(registry_pages(state, deliver, persist))
    results.append(places(state, source, args.areas, deliver, persist))
    if args.extended_areas:
        results.append(places(state, extra_source, args.extended_areas, deliver, persist,
                              key="expanded_places", label="Overture extended"))
    if args.industry_areas:
        categories = [category for labels in ADDITIONAL_INDUSTRY_CATEGORIES.values() for category in labels]
        industry_source = sharded_source(state, "industry_places", extra_areas,
                                         args.shard, args.shards, categories=categories,
                                         page_size=100, timeout=50, use_index=True)
        results.append(places(state, industry_source, args.industry_areas, deliver, persist,
                              key="industry_places", label="Overture additional industries"))
    if args.restaurant_areas:
        restaurants = restaurant_source(state, args.shard, args.shards)
        print(f"Restaurant queue: {len(restaurants.areas)} areas across "
              f"{len({item.country for item in restaurants.areas})} markets", flush=True)
        results.append(places(state, restaurants, args.restaurant_areas, deliver, persist,
                              key="restaurant_places", label="Restaurants",
                              source_name=RESTAURANT_SOURCE))
        print(f"Restaurant totals: received={restaurant_totals['received']} "
              f"{delivery_summary(restaurant_totals)}", flush=True)
        coverage = coverage_summary(state, RESTAURANT_SOURCE)
        print(f"Restaurant coverage: areas={coverage['areas']} countries={coverage['countries']} "
              f"saved={coverage['saved']} empty={coverage['empty']} retry={coverage['retry']}", flush=True)
    if args.commercial_areas:
        commercial = commercial_source(state, args.shard, args.shards)
        print(f"Commercial queue: {len(commercial.areas)} seeded areas across "
              f"{len({item.country for item in commercial.areas})} markets", flush=True)
        results.append(places(state, commercial, args.commercial_areas, deliver, persist,
                              key="commercial_places", label="Commercial places", source_name=COMMERCIAL_SOURCE))
        if args.dry_run:
            print(f"Commercial dry run: candidates={commercial_totals['received']}", flush=True)
        else:
            print(f"Commercial totals: received={commercial_totals['received']} "
                  f"{delivery_summary(commercial_totals)}", flush=True)
    print(f"Collector totals: received={totals['received']} {delivery_summary(totals)}", flush=True)
    return int(any(attempted for attempted, _ in results) and not any(succeeded for _, succeeded in results))


if __name__ == "__main__":
    raise SystemExit(main())
