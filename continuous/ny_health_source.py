"""Published organization websites from New York State's Health Facilities Information System."""

import json
import re
from datetime import date
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from overture_source import public_website


API = "https://health.data.ny.gov/resource/vn5v-hh5r.json"
TERMS = "https://data.ny.gov/dataset/OPEN-NY-Terms-Of-Use/77gx-ii52"
ATTRIBUTION = "New York State Department of Health, Health Facilities Information System."
DISCLAIMER = ("The New York State Department of Health makes no representation, warranty or "
              "guarantee relating to the data or analyses derived from these data.")
FIELDS = "fac_id,facility_name,fac_desc_short,city,state,fac_zip,web_site"
PAGE_SIZE = 100
MAX_RESPONSE = 256_000
FACILITY_ID = re.compile(r"[1-9][0-9]{0,11}")
POSTCODE = re.compile(r"[0-9]{5}(?:-[0-9]{4})?")
INDUSTRY = {
    "HOSP": "Hospitals",
    "HOSP-EC": "Medical Clinics",
    "DTC": "Medical Clinics",
    "DTC-EC": "Medical Clinics",
    "CHHA": "Home Health Care",
    "LHCSA": "Home Health Care",
    "AH": "Assisted Living",
    "EHP": "Assisted Living",
    "NH": "Nursing Homes",
    "RHCF": "Nursing Homes",
}
DIRECTORIES = (
    "care.com", "caring.com", "carelistings.com", "healthgrades.com",
    "medicare.gov", "nursinghomes.com", "ny.gov", "seniorly.com", "webmd.com", "zocdoc.com",
)


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get_page(after):
    query = urlencode({
        "$select": FIELDS,
        "$where": f"fac_id > {after} AND web_site IS NOT NULL",
        "$order": "fac_id ASC",
        "$limit": PAGE_SIZE,
    })
    request = Request(f"{API}?{query}", headers={
        "Accept": "application/json",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with build_opener(_RejectRedirects()).open(request, timeout=20) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("NYSDOH page exceeds the response size limit")
    return json.loads(raw)


def _field(row, name):
    value = row.get(name)
    return value.strip() if isinstance(value, str) else ""


def _business_website(value):
    if value.count("#") == 2 and value.endswith("#"):
        # Some HFIS rows publish an Access hyperlink as display text, URL, trailing separator.
        value = value.split("#")[1]
    if value and "://" not in value:
        value = "https://" + value
    website = public_website([value])
    parsed = urlsplit(website)
    host = parsed.hostname or ""
    if not host or parsed.port is not None or len(website) > 300:
        return ""
    if any(host == blocked or host.endswith("." + blocked) for blocked in DIRECTORIES):
        return ""
    return website


def ny_health_leads(cursor, fetch=_get_page, today=None):
    """Return one ordered page of facility websites and the next facility ID."""
    if not isinstance(cursor, str) or (cursor and not FACILITY_ID.fullmatch(cursor)):
        raise ValueError("Invalid NYSDOH facility cursor")
    after = previous = int(cursor or "0")
    records = fetch(after)
    if not isinstance(records, list) or len(records) > PAGE_SIZE:
        raise ValueError("Malformed NYSDOH facility page")

    accessed = (today or date.today()).isoformat()
    leads = []
    for row in records:
        if not isinstance(row, dict):
            raise ValueError("Malformed NYSDOH facility record")
        identifier = row.get("fac_id")
        if type(identifier) is int:
            identifier = str(identifier)
        if not isinstance(identifier, str) or not FACILITY_ID.fullmatch(identifier) or int(identifier) <= previous:
            raise ValueError("NYSDOH facility IDs are missing or unordered")
        previous = int(identifier)
        name, city = _field(row, "facility_name"), _field(row, "city")
        facility_type = _field(row, "fac_desc_short")
        industry = INDUSTRY.get(facility_type)
        website = _business_website(_field(row, "web_site"))
        if not name or not city or not industry or not website or _field(row, "state") != "New York":
            continue
        postcode = _field(row, "fac_zip")
        lead = {
            "business_name": name[:160], "country": "US", "region": "New York", "city": city[:80],
            "industry": industry, "website": website, "source_ref": f"{API}?fac_id={identifier}",
            "signals": {
                "source_license": TERMS,
                "source_attribution": f"{ATTRIBUTION} Accessed {accessed}. {DISCLAIMER}",
                "source_record_id": identifier,
                "source_business_type": facility_type,
            },
        }
        if POSTCODE.fullmatch(postcode):
            lead["postcode"] = postcode
        leads.append(lead)
    done = len(records) < PAGE_SIZE
    return leads, "" if done else str(previous), done
