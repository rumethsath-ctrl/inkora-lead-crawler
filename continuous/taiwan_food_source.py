"""Taiwan Tourism's public restaurant register; official sites remain research."""
import io
import json
import re
import zipfile
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from asia_source import _public_website

DATASET = "https://data.gov.tw/dataset/7779"
ARCHIVE = "https://media.taiwan.net.tw/XMLReleaseAll_public/v2.0/Zh_tw/Restaurant-json.zip"
LICENSE = "https://data.gov.tw/license"
ATTRIBUTION = (
    "Taiwan Tourism Administration, Ministry of Transportation and Communications; "
    "Restaurant Tourist Information Database, https://data.gov.tw/dataset/7779; "
    "Government Data Open Licence version 1.0. Selected fields normalized by INKORA."
)
PAGE_SIZE = 100
MAX_ARCHIVE = 15_000_000
MAX_DATA = 50_000_000
MAX_ROWS = 100_000
RECORD_ID = re.compile(r"Restaurant_[A-Za-z0-9_]{1,128}\Z")
MEMBER = re.compile(r"Restaurant(?:List)?(?:[-_]Zh_tw)?\.json\Z", re.I)
STATUSES = {"1": "open", "2": "outside_operating_hours", "3": "temporarily_closed", "9": "unconfirmed"}
# Observed WebsiteURL values include government tourism listings and a booking
# platform. Their operators' contact details do not belong to the restaurant.
INTERMEDIARY_HOSTS = ("miaolitravel.net", "khh.travel", "inline.app")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _restaurant_website(value):
    raw = _text(value)
    try:
        target = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (target.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError):
        return ""
    # Check the host before normalization removes query-string listing IDs.
    # Until Taiwan supports website-needed intake, these rows must be skipped.
    if (host == "gov.tw" or host.endswith(".gov.tw")
            or any(host == domain or host.endswith("." + domain) for domain in INTERMEDIARY_HOSTS)):
        return ""
    return _public_website(raw)


def _records(payload):
    if isinstance(payload, dict) and isinstance(payload.get("RestaurantList"), dict):
        payload = payload["RestaurantList"]
    rows = payload.get("Restaurants") if isinstance(payload, dict) else None
    if isinstance(rows, dict):
        rows = rows.get("Restaurant")
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise ValueError("Taiwan restaurant archive has an invalid record collection")
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("Taiwan restaurant archive has an invalid record")
    return rows


def _read_archive(data):
    if len(data) > MAX_ARCHIVE:
        raise ValueError("Taiwan restaurant archive exceeded its byte limit")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = [entry for entry in archive.infolist()
                   if MEMBER.fullmatch(entry.filename.rsplit("/", 1)[-1]) and not entry.is_dir()]
        if len(members) != 1 or members[0].file_size > MAX_DATA:
            raise ValueError("Taiwan restaurant archive has an unexpected data member")
        with archive.open(members[0]) as stream:
            raw = stream.read(MAX_DATA + 1)
        if len(raw) > MAX_DATA:
            raise ValueError("Taiwan restaurant data exceeded its byte limit")
        return _records(json.loads(raw.decode("utf-8-sig")))


def _fetch():
    # The publisher's download route returns a non-ZIP representation for some
    # explicit Accept values. Use its normal download response, then validate it.
    req = Request(ARCHIVE)
    with urlopen(req, timeout=25) as response:
        target = urlsplit(response.geturl())
        if target.scheme != "https" or target.hostname != "media.taiwan.net.tw":
            raise ValueError("Taiwan restaurant feed changed its publishing host")
        raw = response.read(MAX_ARCHIVE + 1)
    return _read_archive(raw)


def _lead(row, identifier):
    name = _text(row.get("RestaurantName"))
    website = _restaurant_website(row.get("WebsiteURL"))
    address = row.get("PostalAddress")
    if not isinstance(address, dict):
        return None
    city = _text(address.get("City"))
    status = str(row.get("ServiceStatus", "9")).strip()
    if status not in STATUSES or not (name and website and city) or len(website) > 300:
        return None
    telephones = row.get("Telephones")
    if isinstance(telephones, dict):
        telephones = telephones.get("Telephone")
    phone = next((_text(item.get("Tel")) for item in telephones
                  if isinstance(item, dict) and _text(item.get("Tel"))), "") if isinstance(telephones, list) else ""
    return {
        "business_name": name[:160], "country": "TW", "city": city[:80],
        "region": _text(address.get("Town"))[:80], "industry": "Restaurants & Food Venues",
        "website": website, "phone": phone[:48], "source_ref": DATASET,
        "signals": {
            "source_license": LICENSE, "source_attribution": ATTRIBUTION,
            "qualification_source": identifier, "source_record_id": identifier,
            "source_business_status": STATUSES[status],
            "source_cuisine_classes": [value for value in row.get("CuisineClasses", []) if type(value) is int][:30]
                if isinstance(row.get("CuisineClasses"), list) else [],
        },
    }


def taiwan_food_leads(cursor, fetch=None):
    """Stable restaurant-ID pages; old cursor is retained unless Desk acknowledges."""
    if not isinstance(cursor, str) or (cursor and not RECORD_ID.fullmatch(cursor)):
        raise ValueError("Invalid Taiwan restaurant cursor")
    rows = (fetch or _fetch)()
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise ValueError("Taiwan restaurant feed returned no valid collection")
    found = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid Taiwan restaurant row")
        identifier = _text(row.get("RestaurantID"))
        if not RECORD_ID.fullmatch(identifier):
            raise ValueError("Taiwan restaurant record omitted a stable identifier")
        if identifier <= cursor:
            continue
        lead = _lead(row, identifier)
        if lead:
            found.setdefault(identifier, lead)
    ids = sorted(found)
    page = ids[:PAGE_SIZE]
    done = len(ids) <= PAGE_SIZE
    return [found[key] for key in page], "" if done else page[-1], done
