"""Lead sources that publish organizational websites in regional directories."""
import csv
import hashlib
import io
import re
import time
from collections.abc import Callable
from functools import lru_cache
from html.parser import HTMLParser
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

ONTARIO_DATASET = "https://open.canada.ca/data/en/dataset/3763e0f9-37ca-40c4-a455-9dffe67e4b85"
ONTARIO_DOWNLOAD = (
    "https://data.ontario.ca/dataset/3763e0f9-37ca-40c4-a455-9dffe67e4b85/"
    "resource/21be9da2-46a0-4ae3-88ba-a8538c4278c0/download/dine_ontario_registered_restaurants_en.csv"
)
ONTARIO_ATTRIBUTION = (
    "Contains information licensed under the Open Government Licence – Ontario. "
    "https://www.ontario.ca/page/open-government-licence-ontario"
)
PAGE_SIZE = 200
MAX_BYTES = 1_000_000
CURSOR_PATTERN = re.compile(r"[0-9a-f]{64}")
DOMAIN_PATTERN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
BLOCKED_DOMAINS = (
    "facebook.com", "fb.com", "instagram.com", "linkedin.com", "lnkd.in",
    "yelp.com", "yelp.ca", "yelp.co.uk", "yelp.com.au", "goo.gl", "linktr.ee",
)


class RestaurantLink(HTMLParser):
    """Read the single official website anchor embedded in a CSV name field."""

    def __init__(self):
        super().__init__()
        self.href = None
        self.active = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "a" and self.href is None:
            self.href = dict(attrs).get("href")
            self.active = self.href is not None

    def handle_endtag(self, tag):
        if tag == "a":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


def public_website(value: str) -> str:
    raw = value.strip()
    if not raw or len(raw) > 300 or re.search(r"[\\\x00-\x20]", raw):
        return ""
    try:
        url = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (url.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        if (
            url.scheme not in ("http", "https") or url.username is not None
            or url.port not in (None, 80, 443) or not DOMAIN_PATTERN.fullmatch(host)
            or host.endswith((".local", ".internal", ".localhost", ".test", ".invalid", ".example"))
            or re.search(r"(?:^|\.)google\.[a-z.]+$", host)
            or any(host == domain or host.endswith("." + domain) for domain in BLOCKED_DOMAINS)
        ):
            return ""
        port = f":{url.port}" if url.port and url.port != {"http": 80, "https": 443}[url.scheme] else ""
        return urlunsplit((url.scheme, host + port, url.path, "", ""))
    except (ValueError, UnicodeError):
        return ""


@lru_cache(maxsize=1)
def _download_ontario_snapshot(utc_hour: int) -> str:
    request = Request(ONTARIO_DOWNLOAD, headers={
        "User-Agent": "INKORA-Lead-Collector/1.0",
        "Accept": "text/csv, application/octet-stream",
    })
    with urlopen(request, timeout=25) as response:
        payload = response.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("Dine Ontario CSV exceeds the download limit")
    return payload.decode("utf-8-sig")


def regional_businesses(
    cursor: str, fetch_snapshot: Callable[[], str] | None = None,
) -> tuple[list[dict], str, bool]:
    """Page through Dine Ontario's directory without collecting personal fields."""
    if cursor and not CURSOR_PATTERN.fullmatch(cursor):
        raise ValueError("Invalid Dine Ontario cursor")
    snapshot = fetch_snapshot() if fetch_snapshot else _download_ontario_snapshot(int(time.time()) // 3600)
    reader = csv.DictReader(io.StringIO(snapshot.lstrip("\ufeff")))
    if not reader.fieldnames or not {"Restaurant name", "City"}.issubset(reader.fieldnames):
        raise ValueError("Unexpected Dine Ontario CSV fields")
    matches = {}
    for row in reader:
        html = (row.get("Restaurant name") or "").strip()
        city = " ".join((row.get("City") or "").split())
        if not city or "<a" not in html.casefold() or len(html) > 2000:
            continue
        link = RestaurantLink()
        link.feed(html)
        link.close()
        name = " ".join("".join(link.parts).split())
        website = public_website(link.href or "")
        if not name or not website:
            continue
        key = hashlib.sha256(f"{name.casefold()}\0{city.casefold()}\0{website}".encode()).hexdigest()
        if key <= cursor:
            continue
        matches[key] = {
            "business_name": name,
            "country": "CA",
            "region": "ON",
            "city": city,
            "industry": "Restaurants",
            "website": website,
            "source_ref": ONTARIO_DATASET,
            "source_attribution": ONTARIO_ATTRIBUTION,
        }
    page = sorted(matches)[:PAGE_SIZE]
    done = len(matches) <= PAGE_SIZE
    return [matches[key] for key in page], "" if done else page[-1], done
