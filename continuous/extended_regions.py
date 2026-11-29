"""Build the extra Overture search areas from open gazetteers."""

import argparse
import io
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

from world_regions import PRIORITY as ESTABLISHED_MARKETS
from world_regions import _bbox, _overlaps, world_regions


HERE = Path(__file__).resolve().parent
DATA = HERE / "extended_regions.json"
COUNTRY = re.compile(r"[A-Z]{2}")
EARLY_MARKETS = ("IN", "LK", "US", "GB", "CA", "AU", "AE", "BR", "ZA", "SG", "JP", "DE", "FR", "MX")
MAX_EXTRA_PER_COUNTRY = 12


def _add(candidates, code, name, lon, lat, population, admin_seat):
    if (not COUNTRY.fullmatch(code) or code == "AQ" or not name or not math.isfinite(lon)
            or not math.isfinite(lat) or not (-180 <= lon <= 180 and -89 < lat < 89)):
        return
    rank = (not admin_seat, -population, name.casefold(), lon, lat)
    bounds = _bbox(lon, lat)
    candidates[code].append((rank, (code, name[:80], bounds)))


def _natural_earth(candidates, file):
    with file.open(encoding="utf-8") as stream:
        features = json.load(stream)["features"]
    for feature in features:
        p = feature["properties"]
        point = feature["geometry"]
        if point["type"] == "Point" and p["pop_max"] > 0:
            lon, lat = point["coordinates"]
            _add(candidates, p["iso_a2"], p["name"].strip(), lon, lat, p["pop_max"], bool(p["adm0cap"]))


def _geonames(candidates, archive):
    with ZipFile(archive) as bundle:
        member = bundle.getinfo("cities1000.txt")
        if member.file_size > 150_000_000:
            raise ValueError("GeoNames snapshot exceeds the expected text size")
        with bundle.open(member) as stream, io.TextIOWrapper(stream, encoding="utf-8") as rows:
            for line in rows:
                f = line.rstrip("\r\n").split("\t")
                if len(f) != 19 or f[6] != "P":
                    continue
                if f[7] in {"PPLH", "PPLQ", "PPLW"}:
                    continue
                _add(candidates, f[8], f[1].strip(), float(f[5]), float(f[4]), int(f[14] or "0"), f[7] == "PPLC")


def build(natural_earth, geonames=None):
    candidates = defaultdict(list)
    _natural_earth(candidates, natural_earth)
    if geonames:
        _geonames(candidates, geonames)
    primary = defaultdict(list)
    for area in world_regions(exclude=ESTABLISHED_MARKETS):
        primary[area[0]].append(area)
    regions = {}
    for country, options in candidates.items():
        previous = list(primary[country])
        extra = []
        for _, item in sorted(options):
            if any(_overlaps(item[2], placed[2]) or item[1].casefold() == placed[1].casefold() for placed in previous):
                continue
            previous.append(item)
            extra.append(item)
            if len(extra) >= MAX_EXTRA_PER_COUNTRY:
                break
        if extra:
            regions[country] = extra
    first = [code for code in EARLY_MARKETS if code in regions]
    countries = first + sorted(set(regions) - set(first), key=lambda code: (bool(primary[code]), code))
    return [regions[code][i] for i in range(MAX_EXTRA_PER_COUNTRY) for code in countries if i < len(regions[code])]


def extended_regions():
    with DATA.open(encoding="utf-8") as stream:
        rows = json.load(stream)
    return [(code, city, tuple(bounds)) for code, city, bounds in rows]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("natural_earth", type=Path)
    parser.add_argument("--geonames", type=Path)
    args = parser.parse_args()
    areas = build(args.natural_earth, args.geonames)
    result = ",\n".join(json.dumps(area, ensure_ascii=False, separators=(",", ":")) for area in areas)
    DATA.write_text("[\n" + result + "\n]\n", encoding="utf-8")
    print(f"{len(areas)} additional city areas in {len({row[0] for row in areas})} markets")
