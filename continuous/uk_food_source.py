"""Retain UK FSA restaurant/takeaway listings even when no website is published."""
import json
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

API = "https://api.ratings.food.gov.uk/Establishments"
SOURCE = "uk-fsa-food-businesses"
LICENSE = "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
ATTRIBUTION = "Food Standards Agency, UK Food Hygiene Rating Scheme open data, Open Government Licence v3.0; fields normalized by INKORA"
PAGE_SIZE = 100
MAX_RESPONSE = 4_000_000
BUSINESS_TYPES = (1, 7844)
MAX_PAGE = 100_000
RECORD_ID = re.compile(r"[1-9][0-9]{0,11}\Z")


def _fetch(business_type, page):
    params = {"businessTypeId": business_type, "pageNumber": page,
              "pageSize": PAGE_SIZE, "sortOptionKey": "alpha"}
    req = Request(API + "?" + urlencode(params), headers={
        "Accept": "application/json", "x-api-version": "2",
        "User-Agent": "INKORA Restaurant Research (+https://inkora-receptionist.vercel.app)",
    })
    with urlopen(req, timeout=25) as response:
        target = urlsplit(response.geturl())
        if target.scheme != "https" or target.hostname != "api.ratings.food.gov.uk":
            raise ValueError("FSA data moved outside its official publishing host")
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("FSA page exceeded its byte limit")
    return json.loads(raw)


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _lead(item, business_type):
    raw_id = item.get("FHRSID")
    identifier = str(raw_id) if type(raw_id) is int else _text(raw_id)
    if not RECORD_ID.fullmatch(identifier):
        raise ValueError("FSA record omitted its stable establishment ID")
    if item.get("BusinessTypeID") != business_type:
        raise ValueError("FSA response did not honor its business-type filter")
    name = _text(item.get("BusinessName"))
    if not name:
        raise ValueError("FSA record omitted its business name")
    lines = list(dict.fromkeys(_text(item.get("AddressLine" + str(number))) for number in range(1, 5)))
    return {
        "business_name": name[:160], "country": "GB", "industry": "Restaurants & Cafés",
        "city": _text(item.get("AddressLine3"))[:80],
        "region": _text(item.get("LocalAuthorityName"))[:80],
        "address": ", ".join(line for line in lines if line)[:300],
        "postcode": _text(item.get("PostCode"))[:20], "phone": _text(item.get("Phone"))[:48],
        "website": None, "contact_status": "website_needed", "source_record_id": identifier,
        "source_ref": API + "/" + identifier,
        "signals": {
            "source_license": LICENSE, "source_attribution": ATTRIBUTION,
            "qualification_source": "official_food_establishment_register",
            "source_business_type": _text(item.get("BusinessType"))[:100],
            "source_business_type_id": business_type,
        },
    }


def _position(cursor):
    if cursor == "":
        return {str(kind): 1 for kind in BUSINESS_TYPES}
    if not isinstance(cursor, str):
        raise ValueError("Invalid FSA cursor")
    try:
        value = json.loads(cursor)
    except (ValueError, TypeError) as error:
        raise ValueError("Invalid FSA cursor") from error
    if (not isinstance(value, dict) or value.get("v") != 1 or set(value) != {"v", "pages"}
            or not isinstance(value.get("pages"), dict) or not value["pages"]
            or not set(value["pages"]).issubset({str(kind) for kind in BUSINESS_TYPES})
            or any(type(page) is not int or not 1 <= page <= MAX_PAGE for page in value["pages"].values())):
        raise ValueError("Invalid FSA page positions")
    return dict(value["pages"])


def uk_food_leads(cursor, fetch=None):
    """One page per unfinished food type; replay is deduplicated by stable FHRSID."""
    pages = _position(cursor)
    rows = []
    seen = set()
    for kind in BUSINESS_TYPES:
        key = str(kind)
        if key not in pages:
            continue
        page = pages[key]
        result = (fetch or _fetch)(kind, page)
        items = result.get("establishments") if isinstance(result, dict) else None
        meta = result.get("meta") if isinstance(result, dict) else None
        if (not isinstance(items, list) or len(items) > PAGE_SIZE or not isinstance(meta, dict)
                or meta.get("returncode") != "OK" or type(meta.get("pageNumber")) is not int
                or meta["pageNumber"] != page or type(meta.get("totalPages")) is not int
                or not 0 <= meta["totalPages"] <= MAX_PAGE or type(meta.get("itemCount")) is not int
                or meta["itemCount"] != len(items) or any(not isinstance(item, dict) for item in items)):
            raise ValueError("FSA returned an invalid page acknowledgment")
        total_pages = meta["totalPages"]
        if not items and page < total_pages:
            raise ValueError("FSA returned an empty page before the end of its results")
        for item in items:
            row = _lead(item, kind)
            identifier = row["source_record_id"]
            if identifier not in seen:
                rows.append(row)
                seen.add(identifier)
        if page >= total_pages:
            del pages[key]
        else:
            pages[key] = page + 1
    done = not pages
    return rows, "" if done else json.dumps({"v": 1, "pages": pages}, separators=(",", ":")), done
