"""Read Taiwan Tourism Administration's daily public lodging dataset."""

import io
import json
import re
import zipfile
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen


DATASET_URL = "https://data.gov.tw/dataset/7780"
LICENSE_URL = "https://data.gov.tw/license"
ARCHIVE_URL = "https://media.taiwan.net.tw/XMLReleaseAll_public/v2.0/Zh_tw/Hotel-json.zip"
ATTRIBUTION = (
    "Taiwan Tourism Administration, Ministry of Transportation and Communications. "
    "Hotel and Homestay Tourist Information Database, https://data.gov.tw/dataset/7780. "
    "Open Government Data License, version 1.0, https://data.gov.tw/license. "
    "Selected fields normalized by INKORA."
)
PAGE_SIZE = 100
MAX_ARCHIVE_BYTES = 30_000_000
MAX_DATA_BYTES = 90_000_000
HOTEL_ID = re.compile(r"Hotel_[A-Za-z0-9_]{1,128}\Z")
HOTEL_MEMBER = re.compile(r"Hotel(?:List)?(?:[-_]Zh_tw)?\.json\Z", re.IGNORECASE)
PUBLIC_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}\Z")
BLOCKED_DOMAINS = (
    "agoda.com", "airbnb.com", "booking.com", "expedia.com", "facebook.com", "fb.com", "goo.gl",
    "hotels.com", "instagram.com", "line.me", "linkedin.com", "linktr.ee", "taiwanstay.net.tw",
    "trip.com", "tripadvisor.com", "youtube.com",
)


def _hotel_records(payload):
    """Accept the Tourism Data Standard's flat or XML-derived JSON array."""
    if isinstance(payload, dict) and isinstance(payload.get("HotelList"), dict):
        payload = payload["HotelList"]
    records = payload.get("Hotels") if isinstance(payload, dict) else None
    if isinstance(records, dict):
        records = records.get("Hotel")
    if not isinstance(records, list) or not records:
        raise ValueError("Taiwan Tourism archive has no hotel records")
    return records


def _read_archive(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        candidates = [
            entry for entry in archive.infolist()
            if HOTEL_MEMBER.fullmatch(entry.filename.rsplit("/", 1)[-1])
        ]
        if len(candidates) != 1 or candidates[0].file_size > MAX_DATA_BYTES:
            raise ValueError("Taiwan Tourism archive has an unexpected hotel listing file")
        return _hotel_records(json.loads(archive.read(candidates[0]).decode("utf-8-sig")))


def _load_records():
    request = Request(ARCHIVE_URL, headers={
        "Accept": "application/zip, application/x-zip-compressed",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with urlopen(request, timeout=25) as response:
        final = urlsplit(response.geturl())
        if final.scheme != "https" or final.hostname != "media.taiwan.net.tw":
            raise ValueError("Taiwan Tourism archive moved outside its publishing host")
        data = response.read(MAX_ARCHIVE_BYTES + 1)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("Taiwan Tourism archive exceeded the configured size limit")
    return _read_archive(data)


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _public_website(value):
    raw = _text(value)
    if not raw or len(raw) > 512 or re.search(r"[\s\\\x00-\x1f]", raw):
        return ""
    if "://" not in raw and not PUBLIC_HOST.fullmatch(raw.partition("/")[0].lower()):
        return ""
    try:
        parsed = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        if (
            parsed.scheme not in {"http", "https"} or parsed.username is not None or parsed.port is not None
            or not PUBLIC_HOST.fullmatch(host) or re.search(r"(?:^|\.)google\.[a-z.]+$", host)
            or host.endswith((".local", ".internal", ".example", ".invalid", ".localhost", ".test", ".onion"))
            or any(host == domain or host.endswith("." + domain) for domain in BLOCKED_DOMAINS)
        ):
            return ""
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except (UnicodeError, ValueError):
        return ""


def _normalize(record, identifier):
    name = _text(record.get("HotelName"))
    website = _public_website(record.get("WebsiteURL"))
    address = record.get("PostalAddress")
    city = _text(address.get("City")) if isinstance(address, dict) else ""
    service_status = record.get("ServiceStatus")
    if not (name and website and city) or service_status not in (None, "", "1", 1) or len(website) > 300:
        return None
    return {
        "business_name": name[:160],
        "country": "TW",
        "city": city[:80],
        "industry": "Hotels",
        "website": website,
        "source_ref": DATASET_URL,
        "signals": {
            "source_license": LICENSE_URL,
            "source_attribution": ATTRIBUTION,
            "qualification_source": identifier,
        },
    }


def asia_leads(cursor):
    """Return up to 100 qualified lodging records after the last confirmed hotel ID."""
    if cursor and not HOTEL_ID.fullmatch(cursor):
        raise ValueError("Invalid Taiwan Tourism hotel cursor")
    matches = {}
    for record in _load_records():
        if not isinstance(record, dict):
            continue
        identifier = _text(record.get("HotelID"))
        if identifier <= cursor or not HOTEL_ID.fullmatch(identifier):
            continue
        lead = _normalize(record, identifier)
        if lead:
            matches[identifier] = lead

    ids = sorted(matches)
    batch = ids[:PAGE_SIZE]
    more = len(ids) > len(batch)
    return [matches[key] for key in batch], batch[-1] if more else "", not more
