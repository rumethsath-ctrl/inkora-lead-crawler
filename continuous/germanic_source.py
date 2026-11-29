"""Read South Tyrol accommodation records published by the Open Data Hub."""

import json
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from official_world_source import _public_website


API = "https://tourism.api.opendatahub.com/v1/Accommodation"
SOURCE_PAGE = "https://databrowser.opendatahub.com/dataset/detail/tourism/v1/Accommodation/"
ATTRIBUTION = "South Tyrol Association of Tourism Organisations (LTS), via Open Data Hub"
LICENSES = {"CC0": "https://creativecommons.org/publicdomain/zero/1.0/"}
TYPES = {"HotelPension": "Hotels", "BedBreakfast": "Bed and breakfast", "Farm": "Farm stay", "Camping": "Camping"}
INTERMEDIARIES = ("airbnb.com", "booking.com", "expedia.com", "hotels.com", "tripadvisor.com", "vrbo.com",
                  "suedtirol.info", "booking-suedtirol.com", "roterhahn.it", "gallorosso.it")
PAGE_SIZE = 100
MAX_RESPONSE = 6_000_000
RECORD_ID = re.compile(r"[0-9A-Z]{16,64}")


def _get_page(page):
    params = {"source": "lts", "pagenumber": page, "pagesize": PAGE_SIZE, "rawsort": "Id",
              "fields": "Id,Active,Source,AccoType,LicenseInfo,AccoDetail"}
    request = Request(f"{API}?{urlencode(params)}", headers={
        "Accept": "application/json",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with urlopen(request, timeout=25) as response:
        body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise ValueError("Open Data Hub response exceeded its size limit")
    return json.loads(body)


def _text(item, field, maximum):
    value = item.get(field)
    return value.strip()[:maximum] if isinstance(value, str) else ""


def _lead(item):
    identifier = _text(item, "Id", 65)
    if item.get("Source") != "lts" or item.get("Active") is not True or not RECORD_ID.fullmatch(identifier):
        return None

    license_info = item.get("LicenseInfo")
    category = item.get("AccoType")
    details = item.get("AccoDetail")
    if not all(isinstance(value, dict) for value in (license_info, category, details)):
        return None
    license_url = LICENSES.get(_text(license_info, "License", 30))
    industry = TYPES.get(_text(category, "Id", 50))
    if license_info.get("ClosedData") is not False or not license_url or not industry:
        return None

    for locale in dict.fromkeys(("it", "de", "en", *details)):
        contact = details.get(locale)
        if not isinstance(contact, dict) or _text(contact, "CountryCode", 5).upper() != "IT":
            continue
        name = _text(contact, "Name", 160)
        city = _text(contact, "City", 80)
        website = _public_website(_text(contact, "Website", 351))
        if not all((name, city, website)):
            continue
        host = urlsplit(website).hostname
        if any(host == domain or host.endswith("." + domain) for domain in INTERMEDIARIES):
            continue
        return {
            "business_name": name, "country": "IT", "region": "South Tyrol", "city": city,
            "industry": industry, "website": website, "source_ref": SOURCE_PAGE + identifier,
            "signals": {"source_license": license_url, "source_attribution": ATTRIBUTION,
                        "qualification_source": "tourism_accommodation_register"},
        }
    return None


def germanic_leads(cursor, fetch=_get_page):
    """Return one page of public business websites from the South Tyrol tourism register."""
    if cursor and (not isinstance(cursor, str) or not re.fullmatch(r"[1-9][0-9]{0,5}", cursor)):
        raise ValueError("Invalid Open Data Hub page cursor")
    page = int(cursor or "1")
    result = fetch(page)
    if not isinstance(result, dict):
        raise ValueError("Invalid Open Data Hub response")
    items, total, current = result.get("Items"), result.get("TotalPages"), result.get("CurrentPage")
    if (type(total) is not int or total < 0 or current != page or not isinstance(items, list)
            or len(items) > PAGE_SIZE or any(not isinstance(item, dict) for item in items)):
        raise ValueError("Invalid Open Data Hub page")
    leads = [row for item in items if (row := _lead(item))]
    done = page >= total
    return leads, "" if done else str(page + 1), done
