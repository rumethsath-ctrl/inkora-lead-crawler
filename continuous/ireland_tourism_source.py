"""Read publicly listed restaurant and café websites from Fáilte Ireland."""

import csv
import hashlib
import io
import re
from urllib.request import Request, urlopen

from overture_source import public_website


CSV_URL = "https://failteireland.azure-api.net/opendata-api/v2/attractions/csv"
DATASET = "https://data.gov.ie/dataset/tourism-activities-and-attractions"
LICENCE = "https://creativecommons.org/licenses/by/4.0/"
ATTRIBUTION = "Fáilte Ireland, Tourism Activities and Attractions (business listings normalized by INKORA)"
USER_AGENT = "INKORA Lead Research (+https://inkora-desk.vercel.app/)"
MAX_BYTES = 4_000_000
MAX_ROWS = 15_000
PAGE_SIZE = 200
COLUMNS = {"Name", "Url", "Address", "County", "Tags"}
FOOD = re.compile(r"\b(?:restaurant|caf[eé])\b", re.IGNORECASE)
EIRCODE = re.compile(r"(?:[A-Z][0-9]{2}|D6W)\s*[0-9A-Z]{4}", re.IGNORECASE)
COUNTIES = frozenset(
    ("Carlow", "Cavan", "Clare", "Cork", "Donegal", "Dublin", "Galway", "Kerry",
     "Kildare", "Kilkenny", "Laois", "Leitrim", "Limerick", "Longford", "Louth",
     "Mayo", "Meath", "Monaghan", "Offaly", "Roscommon", "Sligo", "Tipperary",
     "Waterford", "Westmeath", "Wexford", "Wicklow")
)


def _text(row, key):
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def _city(address, county):
    parts = [part.strip() for part in address.split(",")]
    parts = [part for part in parts if part and not EIRCODE.fullmatch(part)]
    if len(parts) < 2:
        return ""
    candidate = parts[-1]
    if re.fullmatch(r"co(?:unty)?\.?\s+" + re.escape(county), candidate, re.IGNORECASE):
        if len(parts) < 3:
            return ""
        candidate = parts[-2]
    return candidate[:80] if not candidate[0].isdigit() else ""


def _lead(row):
    name = _text(row, "Name")
    county = _text(row, "County").title()
    website = _text(row, "Url")
    if not name or county not in COUNTIES or not website or not FOOD.search(_text(row, "Tags")):
        return None

    website = public_website([website if "://" in website else "https://" + website])
    if not website or len(website) > 300:
        return None

    return {
        "business_name": name[:160],
        "country": "IE",
        "city": _city(_text(row, "Address"), county),
        "region": county,
        "industry": "Restaurants & Cafés",
        "website": website,
        "source_ref": DATASET,
        "signals": {"source_license": LICENCE, "source_attribution": ATTRIBUTION},
    }


def _fetch():
    req = Request(CSV_URL, headers={"Accept": "text/csv", "User-Agent": USER_AGENT})
    with urlopen(req, timeout=20) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Fáilte Ireland CSV response exceeded its byte limit")
    return raw.decode("utf-8-sig")


def ireland_tourism_leads(cursor, fetch=None):
    """Return one bounded page and resume from a stable identity across CSV reorderings."""
    if cursor and (not isinstance(cursor, str) or not re.fullmatch(r"[0-9a-f]{64}", cursor)):
        raise ValueError("Invalid Fáilte Ireland cursor")
    reader = csv.DictReader(io.StringIO((fetch or _fetch)()))
    if not COLUMNS.issubset(reader.fieldnames or ()):
        raise ValueError("Fáilte Ireland CSV omitted its required columns")

    entries = {}
    for index, row in enumerate(reader):
        if index >= MAX_ROWS:
            raise ValueError("Fáilte Ireland CSV exceeded its row limit")
        if not (lead := _lead(row)):
            continue
        fields = ("website", "region", "city", "business_name")
        identity = "\n".join(lead[field].casefold() for field in fields)
        key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        if not cursor or key > cursor:
            entries.setdefault(key, lead)

    keys = sorted(entries)
    done = len(keys) <= PAGE_SIZE
    page = keys[:PAGE_SIZE]
    return [entries[key] for key in page], "" if done else page[-1], done
