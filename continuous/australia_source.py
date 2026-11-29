"""Health, education and welfare organizations from the Australian ACNC register."""

import json
import re
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


DATASET = "https://data.gov.au/data/dataset/acnc-register"
API = "https://data.gov.au/data/api/3/action/datastore_search_sql"
RESOURCE = "8fb32972-24e9-4c95-885e-7140be51be8a"
LICENSE = "https://creativecommons.org/licenses/by/3.0/au/"
ATTRIBUTION = "Australian Charities and Not-for-profits Commission, Australian Government, ACNC Register of Australian charities"
SECTORS = {
    "Advancing_Health": "Healthcare and community health",
    "Advancing_Education": "Education",
    "Advancing_social_or_public_welfare": "Community and welfare services",
}
FIELDS = ("ABN", "Charity_Legal_Name", "Town_City", "State", "Country", "Charity_Website", *SECTORS)
STATES = frozenset(("ACT", "NSW", "NT", "QLD", "SA", "TAS", "VIC", "WA"))
ABN = re.compile(r"[0-9]{11}")
HOST = re.compile(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+")
BLOCKED = ("facebook.com", "fb.com", "instagram.com", "linkedin.com", "linktr.ee", "goo.gl", "yelp.com")
PAGE_SIZE = 120
MAX_RESPONSE = 1_000_000


def _site(value):
    if not isinstance(value, str) or not value.strip() or re.search(r"\s|[\\\x00-\x1f]", value.strip()):
        return ""
    try:
        raw = value.strip()
        url = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (url.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        if (url.scheme not in {"https", "http"} or url.username is not None or url.port is not None
                or not HOST.fullmatch(host) or re.search(r"(?:^|\.)google\.[a-z.]+$", host)
                or any(host == bad or host.endswith("." + bad) for bad in BLOCKED)
                or host.endswith((".invalid", ".local", ".test", ".onion", ".localhost"))):
            return ""
        return urlunsplit((url.scheme, host, url.path, "", ""))
    except (ValueError, UnicodeError):
        return ""


def _label(row, column):
    value = row.get(column)
    return value.strip() if isinstance(value, str) else ""


def _lead(row):
    abn = _label(row, "ABN")
    name = _label(row, "Charity_Legal_Name")
    state = _label(row, "State").upper()
    country = _label(row, "Country").lower()
    website = _site(row.get("Charity_Website"))
    industry = next((sector for key, sector in SECTORS.items() if _label(row, key) == "Y"), "")
    if (not ABN.fullmatch(abn) or not name or not website or not industry or len(website) > 300
            or not (country == "australia" or (not country and state in STATES))):
        return None
    return {
        "business_name": name,
        "country": "AU",
        "city": _label(row, "Town_City"),
        "region": state,
        "industry": industry,
        "website": website,
        "source_ref": "https://abr.business.gov.au/ABN/View?abn=" + abn,
        "signals": {
            "source_license": LICENSE,
            "source_attribution": f"{ATTRIBUTION}, {DATASET}",
            "qualification_source": "ACNC charity purpose and declared website",
        },
    }


def australia_leads(cursor):
    """Fetch a keyset page through the public CKAN DataStore API."""
    if cursor and not ABN.fullmatch(cursor):
        raise ValueError("Invalid ACNC ABN cursor")
    after = cursor or "00000000000"
    fields = ", ".join(f'"{field}"' for field in FIELDS)
    purposes = " OR ".join(f"\"{field}\" = 'Y'" for field in SECTORS)
    sql = (f'SELECT {fields} FROM "{RESOURCE}" '
           f"WHERE \"ABN\" > '{after}' AND \"ABN\" ~ '^[0-9]{{11}}$' "
           f"AND NULLIF(BTRIM(\"Charity_Website\"), '') IS NOT NULL AND ({purposes}) "
           f'ORDER BY "ABN" LIMIT {PAGE_SIZE}')
    req = Request(API + "?" + urlencode({"sql": sql}), headers={
        "Accept": "application/json",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with urlopen(req, timeout=20) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("ACNC response exceeds the research limit")
    payload = json.loads(raw)
    records = payload.get("result", {}).get("records")
    if payload.get("success") is not True or not isinstance(records, list) or len(records) > PAGE_SIZE:
        raise ValueError("Unexpected ACNC data response")
    if not records:
        return [], "", True
    next_cursor = _label(records[-1], "ABN")
    if not ABN.fullmatch(next_cursor) or next_cursor <= after:
        raise ValueError("ACNC cursor did not advance")
    leads = [lead for row in records if (lead := _lead(row)) is not None]
    return leads, next_cursor, len(records) < PAGE_SIZE
