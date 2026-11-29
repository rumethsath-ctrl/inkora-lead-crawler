"""Business websites published in public US and Canadian directories."""

from collections.abc import Callable
import csv
from functools import lru_cache
import io
import re
import time
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


JsonFetch = Callable[[str, dict[str, str]], object]
LeadPage = tuple[list[dict[str, str]], str, bool]

NYC_CERTIFIED_API = "https://data.cityofnewyork.us/resource/ci93-uc8s.json"
NYC_CERTIFIED_DATASET = "https://data.cityofnewyork.us/d/ci93-uc8s"
NYC_CERTIFIED_ATTRIBUTION = "NYC Department of Small Business Services via NYC Open Data"
NYC_PAGE_SIZE = 200
QUEBEC_HOTELS_DATASET = "https://www.donneesquebec.ca/recherche/dataset/sit-quebec-hotels"
QUEBEC_HOTELS_CSV = (
    "https://www.donneesquebec.ca/recherche/dataset/2125099f-486b-422d-bc23-f46864d9b41c/"
    "resource/8ea2fd71-b4e7-4cef-95fc-c36d4a0c44d3/download/sit-quebec-hotels.csv"
)
QUEBEC_HOTELS_ATTRIBUTION = "Ministère du Tourisme du Québec, Hôtels (SIT Québec), CC BY 4.0"
QUEBEC_HOTELS_PAGE_SIZE = 200
QUEBEC_HOTELS_MAX_BYTES = 8 * 1024 * 1024

US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)
EXCLUDED_WEBSITE_DOMAINS = frozenset({
    "facebook.com", "fb.com", "fb.me", "instagram.com", "instagr.am", "linkedin.com",
    "lnkd.in", "yelp.com", "yelpcdn.com", "goo.gl", "maps.google.com",
})
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
GOOGLE_HOST = re.compile(r"(?:(?:www|maps)\.)?google\.(?:com(?:\.[a-z]{2})?|co\.[a-z]{2}|[a-z]{2})", re.ASCII)
QUEBEC_ID = re.compile(r"[a-zA-Z0-9_-]{1,80}")


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _website(value: object) -> str:
    """Keep the published company URL, normalizing only the display format."""
    raw = _text(value)
    if not raw or any(character.isspace() or ord(character) < 32 for character in raw):
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    elif "://" not in raw:
        raw = "https://" + raw
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        port = parsed.port
    except (UnicodeError, ValueError):
        return ""
    labels = host.split(".")
    page_type = parsed.path.split("/", 2)[1:2]
    maps_url = GOOGLE_HOST.fullmatch(host) and (host.startswith("maps.") or page_type == ["maps"])
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username is not None
            or "\\" in raw or len(labels) < 2 or not labels[-1][0:1].isalpha()
            or any(not DNS_LABEL.fullmatch(label) for label in labels)
            or port not in {None, 80, 443}
            or any(host == domain or host.endswith("." + domain) for domain in EXCLUDED_WEBSITE_DOMAINS)
            or maps_url
            or host.endswith((".local", ".internal", ".localhost", ".onion"))):
        return ""
    authority = host if port is None else f"{host}:{port}"
    return urlunsplit((parsed.scheme, authority, parsed.path, parsed.query, ""))


def _vendor_name(row: dict) -> str:
    for key in ("vendor_dba", "vendor_formal_name"):
        name = _text(row.get(key))
        if name and not name.upper().startswith(("ERROR:", "#")):
            return name
    return ""


def nyc_certified_businesses(cursor: str, fetch: JsonFetch) -> LeadPage:
    """Search the official SBS registry for U.S. firms with published websites.

    DCWP's separate issued-license feed does not publish business websites. The
    SBS account number is only used to page and link to its own source record.
    """
    if cursor and not re.fullmatch(r"[0-9]{1,30}", cursor):
        raise ValueError("Invalid NYC certified business cursor")
    conditions = ["website IS NOT NULL", "account_number IS NOT NULL"]
    if cursor:
        conditions.append(f"account_number > '{cursor}'")
    page = fetch(NYC_CERTIFIED_API, {
        "$select": "account_number,vendor_formal_name,vendor_dba,website,city,state,naics_title,naics_sector",
        "$where": " AND ".join(conditions),
        "$order": "account_number ASC",
        "$limit": str(NYC_PAGE_SIZE),
    })
    if not isinstance(page, list) or len(page) > NYC_PAGE_SIZE or any(not isinstance(row, dict) for row in page):
        raise ValueError("Unexpected NYC certified business response")

    leads = []
    last_account = cursor
    for row in page:
        account = _text(row.get("account_number"))
        if not re.fullmatch(r"[0-9]{1,30}", account) or account <= last_account:
            raise ValueError("Unexpected NYC certified business account order")
        last_account = account
        website = _website(row.get("website"))
        name = _vendor_name(row)
        city = _text(row.get("city"))
        region = _text(row.get("state")).upper()
        industry = _text(row.get("naics_title")) or _text(row.get("naics_sector"))
        if not (name and website and city and industry and region in US_STATES):
            continue
        leads.append({
            "business_name": name,
            "country": "US",
            "region": region,
            "city": city,
            "industry": industry,
            "website": website,
            "source_ref": NYC_CERTIFIED_API + "?" + urlencode({"account_number": account}),
            "source_attribution": NYC_CERTIFIED_ATTRIBUTION,
        })
    done = len(page) < NYC_PAGE_SIZE
    return leads, "" if done else last_account, done


@lru_cache(maxsize=1)
def _download_quebec_snapshot(utc_hour: int) -> str:
    """Use one download per process per hour while processing a snapshot."""
    req = Request(QUEBEC_HOTELS_CSV, headers={
        "User-Agent": "INKORA-Lead-Collector/1.0",
        "Accept": "text/csv, application/octet-stream",
    })
    with urlopen(req, timeout=40) as response:
        payload = response.read(QUEBEC_HOTELS_MAX_BYTES + 1)
    if len(payload) > QUEBEC_HOTELS_MAX_BYTES:
        raise ValueError("Québec hotel directory exceeds the download limit")
    return payload.decode("utf-8-sig")


def quebec_hotels(cursor: str, read_snapshot: Callable[[], str] | None = None) -> LeadPage:
    """Read Québec's CC BY 4.0 hotel directory with published company websites."""
    if cursor and not QUEBEC_ID.fullmatch(cursor):
        raise ValueError("Invalid Québec hotel cursor")
    snapshot = read_snapshot() if read_snapshot else _download_quebec_snapshot(int(time.time()) // 3600)
    reader = csv.DictReader(io.StringIO(snapshot.lstrip("\ufeff")), delimiter=";")
    required = {"IdentifiantUnique", "NomEtablissement", "Municipalite", "SiteInternet", "Pays"}
    if not reader.fieldnames or not required.issubset(reader.fieldnames):
        raise ValueError("Unexpected Québec hotel directory fields")

    leads = {}
    for row in reader:
        identifier = _text(row.get("IdentifiantUnique"))
        name = _text(row.get("NomEtablissement"))
        city = _text(row.get("Municipalite"))
        website = _website(row.get("SiteInternet"))
        country = _text(row.get("Pays")).casefold()
        if (not QUEBEC_ID.fullmatch(identifier) or identifier <= cursor
                or not (name and city and website and country in {"", "ca", "canada"})):
            continue
        leads[identifier] = {
            "business_name": name,
            "country": "CA",
            "region": "QC",
            "city": city,
            "industry": "Hotels",
            "website": website,
            "source_ref": QUEBEC_HOTELS_DATASET + "#id=" + quote(identifier, safe=""),
            "source_attribution": QUEBEC_HOTELS_ATTRIBUTION,
        }
    page = sorted(leads)[:QUEBEC_HOTELS_PAGE_SIZE]
    done = len(leads) <= QUEBEC_HOTELS_PAGE_SIZE
    return [leads[identifier] for identifier in page], "" if done else page[-1], done
