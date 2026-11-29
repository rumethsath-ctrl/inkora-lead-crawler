"""Read registered New Zealand charities with published organization websites."""

import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from official_world_source import _public_website


API = "https://www.odata.charities.govt.nz/Organisations"
DATASET = "https://www.charities.govt.nz/charities-in-new-zealand/the-charities-register/open-data"
LICENSE = "https://creativecommons.org/licenses/by/3.0/nz/"
REGISTRY = "https://register.charities.govt.nz/Charity/"
PAGE_SIZE = 120
MAX_RESPONSE = 600_000
SECTORS = {7: "Education", 12: "Healthcare", 16: "Social services", 20: "Aged care"}
COLUMNS = ("OrganisationId", "Name", "CharityRegistrationNumber", "WebSiteURL", "StreetAddressCity",
           "StreetAddressCountry", "PostalAddressCity", "PostalAddressCountry", "RegistrationStatus", "MainSectorId")
REGISTRATION = re.compile(r"CC[0-9]{3,12}")
LOCAL_COUNTRIES = {"", "nz", "new zealand", "aotearoa new zealand"}


def _text(row, field):
    value = row.get(field)
    return value.strip() if isinstance(value, str) else ""


def _lead(row):
    name = _text(row, "Name")
    number = _text(row, "CharityRegistrationNumber").upper()
    website = _public_website(_text(row, "WebSiteURL"))
    industry = SECTORS.get(row.get("MainSectorId"))
    city = _text(row, "StreetAddressCity") or _text(row, "PostalAddressCity")
    country = _text(row, "StreetAddressCountry") or _text(row, "PostalAddressCountry")
    if (not (name and website and industry and city and REGISTRATION.fullmatch(number))
            or country.casefold() not in LOCAL_COUNTRIES or _text(row, "RegistrationStatus") != "Registered"
            or len(website) > 300):
        return None
    return {
        "business_name": name[:160], "country": "NZ", "city": city[:80],
        "industry": industry, "website": website, "source_ref": REGISTRY + number,
        "signals": {
            "source_license": LICENSE,
            "source_attribution": f"Crown copyright. Charities Services, New Zealand Charities Register. {DATASET}. Selected fields normalized by INKORA.",
            "qualification_source": "Charities Register sector and declared website",
        },
    }


def new_zealand_leads(cursor):
    """Walk the official OData API by increasing organization ID."""
    if cursor and not re.fullmatch(r"[1-9][0-9]{0,11}", cursor):
        raise ValueError("Invalid New Zealand charities cursor")
    after = int(cursor or "0")
    sectors = " or ".join(f"MainSectorId eq {sector}" for sector in SECTORS)
    query = {
        "$top": PAGE_SIZE, "$format": "json", "$orderby": "OrganisationId asc", "$select": ",".join(COLUMNS),
        "$filter": (f"OrganisationId gt {after} and RegistrationStatus eq 'Registered' "
                    f"and WebSiteURL ne null and WebSiteURL ne '' and ({sectors})"),
    }
    req = Request(API + "?" + urlencode(query, safe="$,"), headers={
        "Accept": "application/json",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with urlopen(req, timeout=22) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("New Zealand charity response exceeds the research limit")
    records = json.loads(raw).get("d")
    if not isinstance(records, list) or len(records) > PAGE_SIZE:
        raise ValueError("Unexpected New Zealand charity API response")
    if not records:
        return [], "", True
    ids = [item.get("OrganisationId") for item in records]
    if any(type(identifier) is not int or identifier <= after for identifier in ids) or ids != sorted(set(ids)):
        raise ValueError("New Zealand charity cursor did not advance")
    leads = [lead for row in records if (lead := _lead(row)) is not None]
    return leads, str(ids[-1]), len(records) < PAGE_SIZE
