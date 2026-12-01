"""Read bounded pages of public business listings from Overture Places."""

import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


DEFAULT_RELEASE = "2026-11-18.0"
ATTRIBUTION = "https://docs.overturemaps.org/attribution/#places"
FOURSQUARE_NOTICE = "https://opensource.foursquare.com/places-notice-txt/"
LICENSE_URLS = {
    "CDLA-Permissive-2.0": "https://cdla.dev/permissive-2-0/",
    "Apache-2.0": "https://www.apache.org/licenses/LICENSE-2.0",
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
}
CDLA_SOURCES = {
    "meta", "microsoft", "pinmeto", "krick", "renderseo", "dac",
    "brightquery", "birdeye", "uberall", "opentravel", "opentravelalliance",
}
PROVIDER_LICENSES = {
    **dict.fromkeys(CDLA_SOURCES, "CDLA-Permissive-2.0"),
    "foursquare": "Apache-2.0",
    "alltheplaces": "CC0-1.0",
}
INDUSTRY_CATEGORIES = {
    "Dental Clinics": ("dental_clinic",),
    "Med Spas": ("medical_spa",),
    "Medical Clinics": ("outpatient_care_facility",),
    "Real Estate": ("real_estate", "real_estate_service"),
    "Law Firms": ("attorney_or_law_firm",),
    "Hotels": ("hotel",),
    "HVAC & Plumbing": ("hvac_service", "plumbing"),
    "Beauty Salons": ("beauty_salon", "hair_salon", "nail_salon", "barber_shop"),
}
ADDITIONAL_INDUSTRY_CATEGORIES = {
    "Restaurants & Cafés": ("restaurant", "cafe", "coffee_shop"),
    "Auto Repair": ("automotive_repair", "auto_body_shop", "oil_change_station", "tire_shop"),
    "Car Dealers & Rental": ("auto_dealer", "car_rental_service"),
    "Accounting": ("accountant",),
    "Insurance": ("insurance_agency",),
    "Education": ("school", "college_university", "vocational_and_technical_school", "tutoring_service"),
    "Childcare": ("child_care_and_day_care",),
    "Home Services": ("electrician", "roofing", "cleaning_service", "pest_control_service",
                      "contractor", "landscaping", "key_and_locksmith"),
    "Fitness": ("gym", "fitness_studio"),
    "Barbers": ("barber",),
    "Event Venues": ("event_venue",),
    "Funeral Homes": ("funeral_service",),
    "Pharmacies": ("pharmacy",),
    "Logistics": ("courier_and_delivery_service",),
    "Veterinary": ("veterinary_care",),
    "Physiotherapy & Chiropractic": ("physical_therapy", "chiropractic"),
    "Optometry": ("optometry",),
    "Financial Advisers": ("financial_advising",),
    "Business Consulting": ("business_consulting",),
    "Property Management": ("property_management",),
    "Travel": ("travel_agent", "tour_operator"),
    "Wellness": ("spa", "massage_therapy"),
}
# Overture Maps Foundation taxonomy (CC BY 4.0). Select the ten commercial-oriented roots
# published in the 2026-10-21.0 taxonomy CSV and the November 2026 Places guide.
# https://docs.overturemaps.org/guides/places/#category-taxonomy
COMMERCIAL_CATEGORIES = {
    "arts_and_entertainment": "Arts and Entertainment",
    "education": "Education",
    "food_and_drink": "Food and Drink",
    "health_care": "Health Care",
    "lifestyle_services": "Lifestyle Services",
    "lodging": "Lodging",
    "services_and_business": "Services and Business",
    "shopping": "Shopping",
    "sports_and_recreation": "Sports and Recreation",
    "travel_and_transportation": "Travel and Transportation",
}
INDUSTRY_BY_CATEGORY = {
    category: industry
    for industry, categories in (INDUSTRY_CATEGORIES | ADDITIONAL_INDUSTRY_CATEGORIES).items()
    for category in categories
}
BLOCKED_WEBSITES = {
    "facebook.com", "fb.com", "instagram.com", "linkedin.com", "yelp.com",
    "maps.app.goo.gl", "goo.gl", "foursquare.com", "yellowpages.com", "tripadvisor.com",
    "tiktok.com", "reddit.com", "redd.it", "youtube.com", "youtu.be",
}
ROLE_EMAIL_NAMES = {"contact", "hello", "info", "office", "reception", "sales", "support", "enquiries", "inquiries"}
PLACE_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CATEGORY = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*")


class OvertureQueryError(RuntimeError):
    def __init__(self, details):
        details = details.casefold()
        if "out of memory" in details or "outofmemoryexception" in details:
            self.category = "memory"
        elif "unexpected overture place index asset" in details:
            self.category = "index asset"
        elif any(marker in details for marker in ("http", "connection", "ioexception")):
            self.category = "remote read"
        else:
            self.category = "query"
        super().__init__(f"Overture {self.category} failed")


@dataclass(frozen=True)
class Area:
    country: str
    city: str
    bbox: tuple[float, float, float, float]

    def __post_init__(self):
        west, south, east, north = self.bbox
        if not re.fullmatch(r"[A-Z]{2}", self.country) or not self.city.strip():
            raise ValueError("Overture areas require an ISO alpha-2 country code and a city")
        if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
            raise ValueError("Invalid Overture bounding box")
        if east - west > 0.5 or north - south > 0.5:
            raise ValueError("Overture bounding boxes must be at most 0.5 degrees wide and high")


DEFAULT_AREAS = (
    Area("US", "New York", (-74.055, 40.695, -73.952, 40.791)),
    Area("GB", "London", (-0.191, 51.468, -0.065, 51.551)),
    Area("CA", "Toronto", (-79.45, 43.622, -79.317, 43.721)),
    Area("AU", "Sydney", (151.136, -33.925, 151.271, -33.818)),
    Area("AE", "Dubai", (55.209, 25.151, 55.337, 25.249)),
)

# The bbox predicates let DuckDB skip Parquet row groups. Only projected columns
# are transferred. A raw result determines the cursor even when normalization
# drops it, so a page with unusable contacts cannot stall the queue.
PAGE_SQL = """
    SELECT id, names.primary, basic_category, taxonomy,
           list_filter(addresses, address -> address.country = ?)[1],
           list_slice(websites, 1, 8), list_slice(emails, 1, 8),
           phones[1], list_transform(sources, source -> struct_pack(
               provider := source.provider, dataset := source.dataset, license := source.license
           ))
    FROM read_parquet(?)
    WHERE bbox.xmin BETWEEN ? AND ? AND bbox.ymin BETWEEN ? AND ?
      AND id > ?
      AND COALESCE(operating_status, 'open') = 'open'
      AND COALESCE(confidence, 0.0) >= ?
      AND length(websites) > 0
      AND names.primary IS NOT NULL
      AND length(list_filter(addresses, address -> address.country = ?)) > 0
      AND (
        basic_category = ANY(?)
        OR taxonomy.primary = ANY(?)
        OR list_has_any(taxonomy.hierarchy, ?)
        OR list_has_any(taxonomy.alternates, ?)
      )
    ORDER BY id
    LIMIT ?
"""



INDEX_SQL = """
    SELECT DISTINCT assets.aws.href
    FROM read_parquet(?)
    WHERE collection = 'place' AND type = 'Feature'
      AND bbox.xmin <= ? AND bbox.xmax >= ?
      AND bbox.ymin <= ? AND bbox.ymax >= ?
    ORDER BY 1
"""


def region_files(db, release, area):
    west, south, east, north = area.bbox
    index_url = f"https://stac.overturemaps.org/{release}/collections.parquet"
    files = db.execute(INDEX_SQL, [index_url, east, west, north, south]).fetchall()
    prefix = f"https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com/release/{release}/theme=places/type=place/"
    paths = [item[0] for item in files]
    for path in paths:
        if not isinstance(path, str) or not path.startswith(prefix) or not re.fullmatch(r"part-[a-zA-Z0-9_.-]+\.parquet", path[len(prefix):]):
            raise ValueError("Unexpected Overture place index asset")
    return paths


def query_page(path, area, after_id, categories, min_confidence, limit, *, connection=None, indexed_release=None):
    """Query the official remote dataset or an injected DuckDB fixture."""
    if connection is not None:
        west, south, east, north = area.bbox
        params = [
            area.country, path, west, east, south, north, after_id, min_confidence,
            area.country, categories, categories, categories, categories, limit,
        ]
        return connection.execute(PAGE_SQL, params).fetchall()

    import duckdb

    with duckdb.connect(config={"memory_limit": "256MB", "threads": "2"}) as db:
        db.execute("INSTALL httpfs")
        db.execute("LOAD httpfs")
        db.execute("SET s3_region = 'us-west-2'")
        db.execute("SET http_timeout = 12")
        db.execute("SET http_retries = 1")
        if indexed_release:
            path = region_files(db, indexed_release, area)
            if not path:
                return []
        return query_page(path, area, after_id, categories, min_confidence, limit, connection=db)


def public_website(values):
    for value in values or ():
        try:
            parsed = urlsplit(value.strip())
            host = (parsed.hostname or "").rstrip(".").casefold()
            port = parsed.port
        except (ValueError, AttributeError):
            continue
        if (
            parsed.scheme not in {"http", "https"} or parsed.username is not None
            or port not in {None, 80, 443} or "." not in host
            or host.endswith((".localhost", ".local", ".internal", ".test", ".onion"))
            or any(host == blocked or host.endswith("." + blocked) for blocked in BLOCKED_WEBSITES)
            or re.search(r"(?:^|\.)google\.[a-z.]+$", host)
            or re.search(r"[\s\\\x00-\x1f]", value)
        ):
            continue
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) and re.search(r"\.[a-z][a-z0-9-]+$", host):
                return urlunsplit((parsed.scheme, host if port is None else f"{host}:{port}", parsed.path, "", ""))
    return ""


def business_email(emails, website):
    site_host = (urlsplit(website).hostname or "").removeprefix("www.")
    for value in emails or ():
        email = value.strip().casefold()
        local, separator, domain = email.partition("@")
        if separator and local in ROLE_EMAIL_NAMES and domain.removeprefix("www.") == site_host:
            return email
    return ""


def attribution(sources):
    origins = {}
    for source in sources or ():
        if not source:
            continue
        provider = (source.get("provider") or source.get("dataset") or "").split("/")[0]
        label = re.sub(r"[^a-z0-9]", "", provider.casefold())
        license_id = source.get("license") or PROVIDER_LICENSES.get(label)
        # Overture's transformations inherit the published upstream terms.
        if label == "overture" and not source.get("license"):
            continue
        if license_id not in LICENSE_URLS:
            return {}
        origins[provider or "Overture source"] = license_id
    return origins


def normalize(record, area, release, *, broad_industries=False):
    identifier, name, basic, taxonomy, address, sites, emails, phone, sources = record
    website = public_website(sites)
    origins = attribution(sources)
    if not name or not website or not origins or not PLACE_ID.fullmatch(identifier):
        return None
    taxonomy = taxonomy or {}
    labels = (
        taxonomy.get("primary"), *reversed(taxonomy.get("hierarchy") or ()),
        basic, *(taxonomy.get("alternates") or ()),
    )
    industry = next((INDUSTRY_BY_CATEGORY[label] for label in labels if label in INDUSTRY_BY_CATEGORY), None)
    if not industry and broad_industries:
        category = basic or taxonomy.get("primary")
        if isinstance(category, str) and CATEGORY.fullmatch(category):
            industry = COMMERCIAL_CATEGORIES.get(category) or category.replace("_", " ").title()
    address = address or {}
    data_licenses = {license_id: LICENSE_URLS[license_id] for license_id in sorted(set(origins.values()))}
    signals = {
        "overture_gers_id": identifier,
        "overture_release": release,
        "overture_attribution": ATTRIBUTION,
        "overture_providers": origins,
        "overture_licenses": data_licenses,
        "overture_dataset_notice": FOURSQUARE_NOTICE if "Apache-2.0" in data_licenses else None,
        "overture_foursquare_attribution": (
            "Copyright 2024 Foursquare Labs, Inc. Transformed by Overture Maps and normalized by INKORA."
            if "foursquare" in {provider.casefold() for provider in origins} else None
        ),
    }
    return {
        "business_name": name,
        "industry": industry or basic or "Business",
        "country": area.country,
        "region": address.get("region") or "",
        "city": address.get("locality") or area.city,
        "address": address.get("freeform") or "",
        "website": website,
        "email": business_email(emails, website),
        "phone": phone or "",
        "source_ref": f"https://docs.overturemaps.org/attribution/?gers_id={identifier}#places",
        "signals": {key: value for key, value in signals.items() if value is not None},
    }


class OverturePlacesSource:
    def __init__(
        self, areas=DEFAULT_AREAS, release=DEFAULT_RELEASE, categories=None,
        page_size=150, min_confidence=0.7, timeout=75, connection=None, use_index=False,
    ):
        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}\.\d+", release):
            raise ValueError("Use a dated Overture release such as 2026-11-18.0")
        if date.fromisoformat(release.split(".")[0]) < date(2026, 9, 23):
            raise ValueError("Overture releases before September 2026 use the previous Places schema")
        if not 1 <= page_size <= 250 or not 0 <= min_confidence <= 1 or not 5 <= timeout <= 90:
            raise ValueError("Overture page, confidence or timeout setting is out of range")
        self.areas = tuple(areas)
        if not self.areas:
            raise ValueError("Overture requires at least one area")
        self.release = release
        defaults = (key for keys in INDUSTRY_CATEGORIES.values() for key in keys)
        self.categories = sorted(set(categories if categories is not None else defaults))
        if not self.categories or any(not CATEGORY.fullmatch(value) for value in self.categories):
            raise ValueError("Overture requires valid taxonomy category names")
        self.page_size = page_size
        self.min_confidence = min_confidence
        self.timeout = timeout
        self.connection = connection
        self.use_index = use_index
        self.path = f"s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*.parquet"
        queue = (release, self.categories, min_confidence, [asdict(area) for area in self.areas])
        self.queue_id = hashlib.sha256(json.dumps(queue, sort_keys=True).encode()).hexdigest()[:16]

    @classmethod
    def from_env(cls, env=os.environ):
        if env.get("INKORA_OVERTURE_ENABLED", "").casefold() not in {"1", "true"}:
            return None
        areas = env.get("INKORA_OVERTURE_AREAS")
        categories = env.get("INKORA_OVERTURE_CATEGORIES")
        return cls(
            areas=[Area(x["country"], x["city"], tuple(x["bbox"])) for x in json.loads(areas)] if areas else DEFAULT_AREAS,
            release=env.get("INKORA_OVERTURE_RELEASE", DEFAULT_RELEASE),
            categories=[value.strip() for value in categories.split(",") if value.strip()] if categories else None,
            page_size=int(env.get("INKORA_OVERTURE_PAGE_SIZE", "150")),
            min_confidence=float(env.get("INKORA_OVERTURE_MIN_CONFIDENCE", "0.7")),
            timeout=int(env.get("INKORA_OVERTURE_TIMEOUT", "75")),
        )

    def fetch(self, cursor):
        index, after_id = 0, ""
        if cursor:
            queue_id, old_index, old_after = json.loads(cursor)
            if queue_id == self.queue_id:
                if not 0 <= old_index < len(self.areas) or (old_after and not PLACE_ID.fullmatch(old_after)):
                    raise ValueError("Invalid Overture cursor")
                index, after_id = old_index, old_after
        area = self.areas[index]
        if self.connection is None:
            options = {
                "path": self.path, "area": asdict(area), "after_id": after_id,
                "categories": self.categories, "min_confidence": self.min_confidence, "limit": self.page_size + 1,
                "indexed_release": self.release if self.use_index else None,
            }
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve())],
                input=json.dumps(options), capture_output=True, text=True, encoding="utf-8",
                timeout=self.timeout, check=False,
            )
            if result.returncode:
                raise OvertureQueryError(result.stderr)
            records = json.loads(result.stdout)
        else:
            records = query_page(
                self.path, area, after_id, self.categories, self.min_confidence,
                self.page_size + 1, connection=self.connection,
            )
        broad_industries = any(category in COMMERCIAL_CATEGORIES for category in self.categories)
        rows = [
            row for record in records[:self.page_size]
            if (row := normalize(record, area, self.release, broad_industries=broad_industries))
        ]
        if len(records) > self.page_size:
            return rows, json.dumps((self.queue_id, index, records[self.page_size - 1][0])), False
        if index + 1 < len(self.areas):
            return rows, json.dumps((self.queue_id, index + 1, "")), False
        return rows, "", True


if __name__ == "__main__":
    args = json.load(sys.stdin)
    args["area"] = Area(**args["area"])
    print(json.dumps(query_page(**args)))
