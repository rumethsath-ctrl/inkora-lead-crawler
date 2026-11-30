"""Collect public company websites from the Finnish PRH/YTJ Trade Register."""

import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from overture_source import public_website

API = "https://avoindata.prh.fi/opendata-ytj-api/v3/companies"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
ATTRIBUTION = "Finnish Patent and Registration Office (PRH), Finnish Business Information System (YTJ). Selected fields normalized by INKORA."
REGISTERED = "1"
VALID_BUSINESS_ID = "2"
LIMITED_COMPANY = "16"
PAGE_SIZE = 100
MAX_RESPONSE = 4_000_000
BUSINESS_ID = re.compile(r"[0-9]{7}-[0-9]")
CURSOR = re.compile(r"([1-9][0-9]{0,6}):([0-9]{1,2}):([0-9a-f]{1,4})")
SECTORS = (
    ("86230", "Dental Clinics"), ("69101", "Law Firms"),
    ("43220", "HVAC & Plumbing"), ("86210", "Medical Clinics"),
    ("86220", "Medical Clinics"), ("68310", "Real Estate"),
    ("55100", "Hotels"), ("55101", "Hotels"),
    ("56111", "Restaurants & Cafés"), ("56101", "Restaurants & Cafés"),
    ("96210", "Hair Salons"), ("96021", "Hair Salons"),
)
ALL_SECTORS = (1 << len(SECTORS)) - 1


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _object(value):
    return value if isinstance(value, dict) else {}


def _objects(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _current(records, code):
    return next((item for item in _objects(records)
                 if item.get("type") == code and item.get("version") == 1 and not item.get("endDate")), {})


def _city(addresses):
    for address in sorted(_objects(addresses), key=lambda item: item.get("type") != 1):
        if address.get("country") not in (None, "", "FI"):
            continue
        offices = _objects(address.get("postOffices"))
        for code in ("1", "3", "2"):
            city = next((_text(item.get("city")) for item in offices
                         if item.get("languageCode") == code and _text(item.get("city"))), "")
            if city:
                return city[:80]
    return ""


def _lead(row, code, industry):
    if (row.get("tradeRegisterStatus") != REGISTERED or row.get("status") != VALID_BUSINESS_ID
            or row.get("endDate") or not _current(row.get("companyForms"), LIMITED_COMPANY)
            or _object(row.get("mainBusinessLine")).get("type") != code
            or any(not s.get("endDate") for s in _objects(row.get("companySituations")))):
        return None
    reference = _text(_object(row.get("businessId")).get("value"))
    name = _text(_current(row.get("names"), "1").get("name"))
    city = _city(row.get("addresses"))
    site = _text(_object(row.get("website")).get("url"))
    website = public_website([site if "://" in site else "https://" + site]) if site else ""
    if not (BUSINESS_ID.fullmatch(reference) and name and city and website and len(website) <= 300):
        return None
    return {
        "business_name": name[:160], "country": "FI", "city": city,
        "industry": industry, "website": website,
        "source_ref": API + "?" + urlencode({"businessId": reference}),
        "signals": {"source_license": LICENSE, "source_attribution": ATTRIBUTION},
    }


def _fetch(code, page):
    query = urlencode({"mainBusinessLine": code, "companyForm": "OY", "page": page})
    request = Request(f"{API}?{query}", headers={
        "Accept": "application/json", "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with urlopen(request, timeout=20) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Finland company register response exceeds its size limit")
    return json.loads(raw)


def finland_company_leads(cursor, fetch=None):
    """Read one provider page and rotate unfinished sectors before advancing the page."""
    page, sector, remaining = 1, 0, ALL_SECTORS
    if cursor:
        match = CURSOR.fullmatch(cursor) if isinstance(cursor, str) else None
        if not match:
            raise ValueError("Invalid Finland company register cursor")
        page, sector = int(match[1]), int(match[2])
        remaining = int(match[3], 16)
        if sector >= len(SECTORS) or remaining & ~ALL_SECTORS or not remaining & (1 << sector):
            raise ValueError("Finland company register cursor is out of range")
    code, industry = SECTORS[sector]
    payload = _object((fetch or _fetch)(code, page))
    total, rows = payload.get("totalResults"), payload.get("companies")
    if (type(total) is not int or total < 0 or not isinstance(rows, list)
            or len(rows) > PAGE_SIZE or any(not isinstance(row, dict) for row in rows)):
        raise ValueError("Unexpected Finland company register page")

    offset = (page - 1) * PAGE_SIZE
    # The API returns page 1 for an out-of-range request. This can happen when a sector shrinks.
    expected = min(PAGE_SIZE, max(0, total - offset))
    if expected and len(rows) != expected:
        raise ValueError("Finland company register page has an unexpected row count")
    leads = {}
    for row in rows if expected else ():
        if lead := _lead(row, code, industry):
            leads[lead["source_ref"]] = lead
    if total <= page * PAGE_SIZE:
        remaining &= ~(1 << sector)
    if not remaining:
        return list(leads.values()), "", True
    for index in range(sector + 1, sector + len(SECTORS) + 1):
        next_page, next_sector = page + index // len(SECTORS), index % len(SECTORS)
        if remaining & (1 << next_sector):
            return list(leads.values()), f"{next_page}:{next_sector}:{remaining:x}", False
