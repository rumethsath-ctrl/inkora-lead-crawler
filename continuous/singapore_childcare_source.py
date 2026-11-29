"""Collect declared organization websites from Singapore's ECDA centre listing."""

import json
import re
from datetime import date
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from official_world_source import _public_website


API = "https://data.gov.sg/api/action/datastore_search"
RESOURCE = "d_696c994c50745b079b3684f0e90ffc53"
SOURCE = f"https://data.gov.sg/datasets/{RESOURCE}/view"
LICENSE = "https://developers.data.gov.sg/open-data-licence"
USER_AGENT = "INKORA Lead Research (+https://inkora-desk.vercel.app/)"
FIELDS = "_id,centre_code,centre_name,centre_website,website_lifesg,postal_code"
PAGE_SIZE = 100
MAX_RESPONSE_BYTES = 900_000
CENTRE_CODE = re.compile(r"[A-Za-z0-9_-]{1,40}")
POSTCODE = re.compile(r"[0-9]{6}")
DIRECTORY_DOMAINS = ("data.gov.sg", "ecda.gov.sg", "lifesg.gov.sg", "preschool.edu.sg", "tinyurl.com")


def _fetch(offset):
    query = urlencode({"resource_id": RESOURCE, "limit": PAGE_SIZE, "offset": offset,
                      "sort": "_id asc", "fields": FIELDS})
    request = Request(f"{API}?{query}", headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with urlopen(request, timeout=25) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Singapore centre dataset response exceeded its size limit")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("success") is not True:
        raise ValueError("Singapore centre dataset query failed")
    return data.get("result")


def _text(row, key):
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def _site(row):
    for column in ("centre_website", "website_lifesg"):
        website = _public_website(_text(row, column))
        host = urlsplit(website).hostname or ""
        if 0 < len(website) <= 300 and not any(
            host == domain or host.endswith("." + domain) for domain in DIRECTORY_DOMAINS
        ):
            return website
    return ""


def singapore_childcare_leads(cursor, fetch=_fetch):
    """Return one projected API page and its next ordered offset."""
    if cursor and (not isinstance(cursor, str) or not re.fullmatch(r"[1-9][0-9]{0,5}", cursor)):
        raise ValueError("Invalid Singapore centre dataset cursor")
    offset = int(cursor or "0")
    result = fetch(offset)
    if not isinstance(result, dict):
        raise ValueError("Invalid Singapore centre result")
    records, total = result.get("records"), result.get("total")
    if (not isinstance(records, list) or len(records) > PAGE_SIZE or any(not isinstance(row, dict) for row in records)
            or type(total) is not int or total < 0 or len(records) > max(0, total - offset)):
        raise ValueError("Invalid Singapore centre result page")
    ids = [row.get("_id") for row in records]
    if any(type(value) is not int or value < 1 for value in ids) or ids != sorted(set(ids)):
        raise ValueError("Singapore centre dataset did not return stable ordered records")

    attribution = (f"Contains information from Listing of Centres, accessed on {date.today().isoformat()} "
                   "from the Early Childhood Development Agency via data.gov.sg, under the Singapore Open Data Licence 1.0.")
    leads = {}
    for row in records:
        code = _text(row, "centre_code")
        name = _text(row, "centre_name")
        website = _site(row)
        if not CENTRE_CODE.fullmatch(code) or not name or not website or code in leads:
            continue
        signals = {"source_attribution": attribution, "source_license": LICENSE, "registry_id": code}
        postcode = _text(row, "postal_code")
        if POSTCODE.fullmatch(postcode):
            signals["postal_code"] = postcode
        leads[code] = {"business_name": name[:160], "country": "SG", "city": "Singapore",
                       "industry": "Childcare and early education", "website": website,
                       "source_ref": SOURCE, "signals": signals}

    next_offset = offset + len(records)
    if next_offset < total and not records:
        raise ValueError("Singapore centre dataset returned an unexpectedly empty page")
    done = next_offset >= total
    return list(leads.values()), "" if done else str(next_offset), done
