"""City-centered, deterministic search regions derived from public-domain Natural Earth points.

Build the adjacent JSON with the Natural Earth 5.1.2 populated places, simple GeoJSON:
  https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_10m_populated_places_simple.geojson
  python world_regions.py /path/to/ne_10m_populated_places_simple.geojson

Terms: https://www.naturalearthdata.com/about/terms-of-use/
These rectangles are local search areas. Their labels come from the source's
ISO alpha-2 field. They do not create country boundaries or claim full coverage.
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

SOURCE = "Natural Earth 1:10m populated places (simple), v5.1.2, public domain"
DATA = Path(__file__).with_name("world_regions.json")
PRIORITY = ("US", "GB", "CA", "AU", "AE")
REGION_CODE = re.compile(r"^[A-Z]{2}$")
MAX_CITIES_PER_COUNTRY = 3
HALF_WIDTH_KM = 8.0

Region = tuple[str, str, tuple[float, float, float, float]]


def _bbox(longitude, latitude):
    half_latitude = HALF_WIDTH_KM / 111.32
    # Cap high-latitude rectangles to the Overture reader's 0.5 degree limit.
    half_longitude = min(0.249999, half_latitude / math.cos(math.radians(latitude)))
    return (
        round(max(-180.0, longitude - half_longitude), 6),
        round(max(-90.0, latitude - half_latitude), 6),
        round(min(180.0, longitude + half_longitude), 6),
        round(min(90.0, latitude + half_latitude), 6),
    )


def _overlaps(first, second):
    return first[0] < second[2] and first[2] > second[0] and first[1] < second[3] and first[3] > second[1]


def build_regions(features) -> list[Region]:
    candidates = defaultdict(list)
    for feature in features:
        fields = feature.get("properties") or {}
        point = feature.get("geometry") or {}
        country = str(fields.get("iso_a2") or "").upper()
        city = str(fields.get("name") or "").strip()
        coords = point.get("coordinates") or ()
        population = fields.get("pop_max")
        if (
            not REGION_CODE.fullmatch(country)
            or country in {"AQ", "XK"}
            or not city
            or not isinstance(population, int)
            or population <= 0
            or point.get("type") != "Point"
            or len(coords) != 2
        ):
            continue
        longitude, latitude = coords
        if not (-180 <= longitude <= 180 and -89 < latitude < 89):
            continue
        # Start each market at its capital if present. Then prefer larger cities.
        rank = (not bool(fields.get("adm0cap")), -population, city.casefold(), longitude, latitude)
        candidates[country].append((rank, (country, city, _bbox(longitude, latitude))))

    selected = {}
    for country, options in candidates.items():
        picked: list[Region] = []
        for _, region in sorted(options):
            if any(region[1].casefold() == prior[1].casefold() or _overlaps(region[2], prior[2])
                   for prior in picked):
                continue
            picked.append(region)
            if len(picked) == MAX_CITIES_PER_COUNTRY:
                break
        selected[country] = picked

    countries = [code for code in PRIORITY if code in selected]
    countries.extend(sorted(selected.keys() - set(PRIORITY)))
    # Round-robin by city rank before spending another turn in the same country.
    return [
        selected[code][rank]
        for rank in range(MAX_CITIES_PER_COUNTRY)
        for code in countries
        if len(selected[code]) > rank
    ]


@lru_cache(maxsize=1)
def _read_regions() -> tuple[Region, ...]:
    with DATA.open(encoding="utf-8") as stream:
        rows = json.load(stream)
    return tuple((code, city, tuple(bounds)) for code, city, bounds in rows)


def world_regions(exclude=(), max_per_country=MAX_CITIES_PER_COUNTRY) -> tuple[Region, ...]:
    """Return ordered (ISO alpha-2, city, (west, south, east, north)) tuples."""
    if not 1 <= max_per_country <= MAX_CITIES_PER_COUNTRY:
        raise ValueError(f"max_per_country must be between 1 and {MAX_CITIES_PER_COUNTRY}")
    excluded = {code.upper() for code in exclude}
    counts: dict[str, int] = defaultdict(int)
    output = []
    for region in _read_regions():
        code = region[0]
        if code not in excluded and counts[code] < max_per_country:
            output.append(region)
            counts[code] += 1
    return tuple(output)


if __name__ == "__main__":
    with Path(sys.argv[1]).open(encoding="utf-8") as source:
        regions = build_regions(json.load(source)["features"])
    DATA.write_text("[\n" + ",\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":"))
                                        for row in regions) + "\n]\n", encoding="utf-8")
    print(f"{len(regions)} city search areas across {len({row[0] for row in regions})} codes")
