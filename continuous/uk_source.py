"""Import England's official CQC care directory without an API key."""
from __future__ import annotations

import csv
import io
import re
import time
import zipfile
from functools import lru_cache
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen

DIRECTORY_PAGE = "https://www.cqc.org.uk/about-us/transparency/using-cqc-data"
ATTRIBUTION = (
    "Contains Care Quality Commission information licensed under the Open Government "
    "Licence v3.0: https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
)
PAGE_SIZE = 400
ZIP_LIMIT = 12 * 1024 * 1024
CSV_LIMIT = 50 * 1024 * 1024
HEADERS = frozenset({
    "Name",
    "Address",
    "Service's website (if available)",
    "Service types",
    "Local authority",
    "Region",
    "CQC Location ID (for office use only)",
})
LOCATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{1,63}")
DIRECTORY_ZIP = re.compile(r"/system/files/(?:\d{4}-\d{2}/)?[^/]*CQC_directory\.zip$", re.I)
DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
BLOCKED_SITES = (
    "facebook.com", "fb.com", "fb.me", "instagram.com", "linkedin.com", "lnkd.in",
    "yelp.com", "yelp.co.uk", "goo.gl", "linktr.ee", "cqc.org.uk",
)


class DirectoryLink(HTMLParser):
    def __init__(self):
        super().__init__()
        self.url = None

    def handle_starttag(self, tag, attrs):
        if self.url or tag != "a":
            return
        href = dict(attrs).get("href")
        if href:
            url = urlsplit(urljoin(DIRECTORY_PAGE, href))
            if (url.scheme, url.netloc) == ("https", "www.cqc.org.uk") and DIRECTORY_ZIP.fullmatch(url.path):
                self.url = url.geturl()


def _official_download(url, size, accept):
    req = Request(url, headers={"User-Agent": "INKORA-Lead-Collector/1.0", "Accept": accept})
    with urlopen(req, timeout=45) as response:
        final = urlsplit(response.geturl())
        if (final.scheme, final.netloc) != ("https", "www.cqc.org.uk"):
            raise ValueError("CQC download redirected outside the official site")
        data = response.read(size + 1)
    if len(data) > size:
        raise ValueError("CQC download exceeds the size limit")
    return data


@lru_cache(maxsize=1)
def _download_snapshot(_day):
    parser = DirectoryLink()
    parser.feed(_official_download(DIRECTORY_PAGE, 2 * 1024 * 1024, "text/html").decode("utf-8"))
    if not parser.url:
        raise ValueError("The official CQC directory ZIP link was not found")

    blob = _official_download(parser.url, ZIP_LIMIT, "application/zip, application/octet-stream")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        csvs = [entry for entry in archive.infolist() if entry.filename.lower().endswith(".csv") and not entry.is_dir()]
        if len(csvs) != 1 or csvs[0].file_size > CSV_LIMIT:
            raise ValueError("Unexpected files in the CQC directory archive")
        with archive.open(csvs[0]) as stream:
            data = stream.read(CSV_LIMIT + 1)
    if len(data) > CSV_LIMIT:
        raise ValueError("CQC directory exceeds the unpacked size limit")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def _provider_website(value):
    raw = str(value or "").strip()
    if not raw or len(raw) > 300 or re.search(r"[\s\\\x00-\x1f]", raw):
        return ""
    try:
        url = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (url.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if (url.scheme not in {"http", "https"} or url.username is not None
                or url.port not in {None, 80, 443} or not DOMAIN.fullmatch(host)):
            return ""
    except (ValueError, UnicodeError):
        return ""
    if (host in {"nhs.uk", "www.nhs.uk"} or re.search(r"(?:^|\.)google\.[a-z.]+$", host)
            or host.endswith((".local", ".localhost", ".internal", ".test", ".invalid", ".example"))
            or any(host == suffix or host.endswith("." + suffix) for suffix in BLOCKED_SITES)):
        return ""
    port = f":{url.port}" if url.port and (url.scheme, url.port) not in {("http", 80), ("https", 443)} else ""
    return urlunsplit((url.scheme, host + port, url.path, url.query, ""))


def _industry(service_types):
    types = service_types.casefold()
    if re.search(r"\b(?:dentist|dentists|dental)\b", types):
        return "Dental clinics"
    if "hospital" in types:
        return "Hospitals"
    if re.search(r"\b(?:doctor|doctors|gp|gps|clinic|clinics)\b", types):
        return "Medical clinics"
    if "homecare" in types or "domiciliary" in types:
        return "Home care services"
    if "nursing home" in types or "residential home" in types or "care home" in types:
        return "Care homes"
    return "Health and social care"


def uk_businesses(cursor: str, read_snapshot=None) -> tuple[list[dict], str, bool]:
    """Return one page of business websites with CQC provenance."""
    if cursor and not LOCATION_ID.fullmatch(cursor):
        raise ValueError("Invalid CQC location cursor")
    snapshot = read_snapshot() if read_snapshot else _download_snapshot(int(time.time()) // 86400)
    rows = csv.reader(io.StringIO(snapshot.lstrip("\ufeff"), newline=""))
    header = next((row for _, row in zip(range(12), rows) if HEADERS.issubset(row)), None)
    if header is None:
        raise ValueError("The expected CQC directory columns were not found")

    positions = {name: header.index(name) for name in HEADERS}
    leads = {}
    for values in rows:
        if len(values) != len(header):
            continue
        identifier = values[positions["CQC Location ID (for office use only)"]].strip()
        name = values[positions["Name"]].strip()
        website = _provider_website(values[positions["Service's website (if available)"]])
        if not (LOCATION_ID.fullmatch(identifier) and identifier > cursor and name and website):
            continue
        address = [value.strip() for value in values[positions["Address"]].split(",") if value.strip()]
        authority = values[positions["Local authority"]].strip()
        leads.setdefault(identifier, {
            "business_name": name,
            "country": "GB",
            "city": address[-1] if len(address) >= 2 else authority,
            "region": values[positions["Region"]].strip() or "England",
            "website": website,
            "industry": _industry(values[positions["Service types"]]),
            "source_ref": "https://www.cqc.org.uk/location/" + identifier,
            "source_attribution": ATTRIBUTION,
        })
    page = sorted(leads)[:PAGE_SIZE]
    done = len(leads) <= PAGE_SIZE
    return [leads[identifier] for identifier in page], "" if done else page[-1], done
