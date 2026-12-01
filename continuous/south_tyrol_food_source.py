"""Read public restaurant websites from South Tyrol's Open Data Hub listings."""

import json
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from official_world_source import _public_website


API = "https://tourism.api.opendatahub.com/v1/ODHActivityPoi"
LICENCE = "https://creativecommons.org/publicdomain/zero/1.0/"
ATTRIBUTION = "South Tyrol Association of Tourism Organisations (LTS), via Open Data Hub"
PAGE_SIZE = 100
MAX_RESPONSE = 6_000_000
RECORD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
FOOD_TAGS = ("restaurants", "restaurants gasthäuser", "bars cafes bistros", "pizzerias")
ITALY_NAMES = {"italy", "italia", "italien", "italie"}
INTERMEDIARIES = (
    "airbnb.com", "booking.com", "expedia.com", "hotels.com", "tripadvisor.com",
    "tripadvisor.it", "thefork.com", "thefork.it", "quandoo.com", "quandoo.it",
    "opentable.com", "suedtirol.info", "booking-suedtirol.com", "roterhahn.it",
    "gallorosso.it", "opendatahub.com", "x.com", "twitter.com", "t.me", "wa.me",
)


def _get_page(page):
    params = {
        "tagfilter": ",".join(FOOD_TAGS), "active": "true", "rawsort": "Id",
        "pagesize": PAGE_SIZE, "pagenumber": page,
        "fields": "Id,Active,Source,Detail,ContactInfos,LicenseInfo,ODHTags",
    }
    request = Request(f"{API}?{urlencode(params)}", headers={
        "Accept": "application/json",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with urlopen(request, timeout=25) as response:
        if urlsplit(response.geturl()).hostname != "tourism.api.opendatahub.com":
            raise ValueError("Unexpected Open Data Hub response host")
        body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise ValueError("Open Data Hub response exceeded its size limit")
    return json.loads(body)


def _text(item, field, maximum):
    value = item.get(field)
    return value.strip()[:maximum] if isinstance(value, str) else ""


def _lead(item):
    identifier = _text(item, "Id", 101)
    if item.get("Active") is not True or item.get("Source") != "lts" or not RECORD_ID.fullmatch(identifier):
        return None
    licence = item.get("LicenseInfo")
    contacts, details, tags = item.get("ContactInfos"), item.get("Detail"), item.get("ODHTags")
    if (not isinstance(licence, dict) or licence.get("ClosedData") is not False
            or licence.get("License") != "CC0" or not isinstance(contacts, dict)
            or not isinstance(details, dict) or not isinstance(tags, list)):
        return None
    food_tags = sorted({tag.get("Id") for tag in tags
                        if isinstance(tag, dict) and isinstance(tag.get("Id"), str)
                        and tag["Id"] in FOOD_TAGS})
    if not food_tags:
        return None

    for locale in dict.fromkeys(("en", "it", "de", *contacts)):
        contact, detail = contacts.get(locale), details.get(locale)
        if not isinstance(contact, dict):
            continue
        code = _text(contact, "CountryCode", 5).upper()
        country_name = _text(contact, "CountryName", 40).casefold()
        if code != "IT" and (code or country_name not in ITALY_NAMES):
            continue
        name = _text(detail, "Title", 160) if isinstance(detail, dict) else ""
        if not name or name == ".":
            name = _text(contact, "CompanyName", 160)
        website = _public_website(_text(contact, "Url", 351))
        if not name or name == "." or not website:
            continue
        host = urlsplit(website).hostname
        if any(host == domain or host.endswith("." + domain) for domain in INTERMEDIARIES):
            continue
        return {
            "business_name": name, "country": "IT", "region": "South Tyrol",
            "city": _text(contact, "City", 80), "industry": "Restaurants & Cafés",
            "website": website, "source_ref": f"{API}/{identifier}",
            "signals": {
                "source_license": LICENCE, "source_attribution": ATTRIBUTION,
                "source_license_holder": _text(licence, "LicenseHolder", 350),
                "source_record_id": identifier, "source_food_tags": food_tags,
                "qualification_source": "tourism_restaurant_register",
            },
        }
    return None


def south_tyrol_food_leads(cursor, fetch=_get_page):
    """Return one sorted API page; publishing/email enrollment is handled elsewhere."""
    if not isinstance(cursor, str) or (cursor and not re.fullmatch(r"[1-9][0-9]{0,5}", cursor)):
        raise ValueError("Invalid South Tyrol restaurant page cursor")
    page = int(cursor or "1")
    result = fetch(page)
    if not isinstance(result, dict):
        raise ValueError("Invalid Open Data Hub restaurant response")
    items, total, current = result.get("Items"), result.get("TotalPages"), result.get("CurrentPage")
    if (type(total) is not int or total < 0 or type(current) is not int or current != page
            or not isinstance(items, list) or len(items) > PAGE_SIZE
            or any(not isinstance(item, dict) for item in items)
            or (not items and page < total) or (items and total == 0)):
        raise ValueError("Invalid Open Data Hub restaurant page")
    leads = [lead for item in items if (lead := _lead(item))]
    done = page >= total
    return leads, "" if done else str(page + 1), done
