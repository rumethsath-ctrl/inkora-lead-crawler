"""Read public organization websites from the Research Organization Registry."""

import json
import re
from collections import deque
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from overture_source import public_website


ROR_API = "https://api.ror.org/v2/organizations"
USER_AGENT = "INKORA Lead Research (+https://inkora-desk.vercel.app/)"
ROR_LINK = re.compile(r"https://ror\.org/0[a-z0-9]{8}")
COUNTRY_CODES = frozenset("""
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ
BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ
CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ
DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR
GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY
HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP
KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY
MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ
NA NC NE NF NG NI NL NO NP NR NU NZ OM
PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW
SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ
TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ
VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split())
PRIORITY = ("LK", "BR", "ZA", "DE", "JP", "US", "IN", "AU", "GB", "CA", "AE")
COUNTRY_QUEUE = PRIORITY + tuple(sorted(COUNTRY_CODES - set(PRIORITY)))
INDUSTRIES = {
    "healthcare": "Healthcare organization",
    "education": "Education institution",
    "company": "Research company",
}
API_PAGE_SIZE = 20
API_MAX_PAGE = 500
PAGES_PER_RUN = 3
MAX_RESPONSE_BYTES = 1_000_000


def _fetch_page(country, page):
    organization_types = " OR ".join(f"types:{kind}" for kind in INDUSTRIES)
    query = f"status:active AND ({organization_types}) AND locations.geonames_details.country_code:{country}"
    url = ROR_API + "?" + urlencode({"query.advanced": query, "page": page})
    request = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with urlopen(request, timeout=20) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError("ROR response exceeded its size limit")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("errors"):
        raise RuntimeError("ROR returned an invalid response")
    total = data.get("number_of_results")
    items = data.get("items")
    if type(total) is not int or total < 0 or not isinstance(items, list) or len(items) > API_PAGE_SIZE:
        raise RuntimeError("ROR returned an invalid result page")
    return items, min(API_MAX_PAGE, (total + API_PAGE_SIZE - 1) // API_PAGE_SIZE)


def _lead(record, country):
    if not isinstance(record, dict) or record.get("status") != "active":
        return None
    source_ref = record.get("id")
    if not isinstance(source_ref, str) or not ROR_LINK.fullmatch(source_ref):
        return None
    industry = next((label for kind, label in INDUSTRIES.items() if kind in record.get("types", [])), "")
    if not industry:
        return None
    display = next((item.get("value") for item in record.get("names", [])
                    if "ror_display" in item.get("types", [])), None)
    location = next((details for item in record.get("locations", [])
                     if (details := item.get("geonames_details", {})).get("country_code") == country), None)
    website = public_website(
        item.get("value", "") for item in record.get("links", []) if item.get("type") == "website"
    )
    if not isinstance(display, str) or not display.strip() or not location or not website or len(website) > 300:
        return None
    return {
        "business_name": display.strip()[:160],
        "country": country,
        "city": (location.get("name") or "")[:80],
        "region": (location.get("country_subdivision_name") or "")[:80],
        "industry": industry,
        "website": website,
        "source_ref": source_ref,
        "signals": {
            "source_attribution": "Research Organization Registry (ROR)",
            "source_license": "https://creativecommons.org/publicdomain/zero/1.0/",
        },
    }


def _queue(cursor):
    if not cursor:
        return deque((country, 1) for country in COUNTRY_QUEUE)
    if len(cursor) > 4_000:
        raise ValueError("ROR cursor exceeded its size limit")
    state = json.loads(cursor)
    if not isinstance(state, list) or len(state) > len(COUNTRY_QUEUE):
        raise ValueError("Invalid ROR cursor")
    queue = deque()
    seen = set()
    for entry in state:
        if not isinstance(entry, list) or len(entry) != 2:
            raise ValueError("Invalid ROR cursor entry")
        country, page = entry
        if (not isinstance(country, str) or country not in COUNTRY_CODES or country in seen
                or type(page) is not int or not 1 <= page <= API_MAX_PAGE):
            raise ValueError("Invalid ROR country or page")
        queue.append((country, page))
        seen.add(country)
    return queue


def ror_leads(cursor):
    """Fetch up to three API pages, rotating countries before fetching their next page."""
    queue = _queue(cursor)
    leads = {}
    successful_pages = 0
    last_error = None
    for _ in range(min(PAGES_PER_RUN, len(queue))):
        country, page = queue.popleft()
        try:
            items, last_page = _fetch_page(country, page)
        except (URLError, TimeoutError) as error:
            queue.append((country, page))
            last_error = error
            if isinstance(error, HTTPError) and error.code == 429:
                break
            continue
        successful_pages += 1
        for record in items:
            if row := _lead(record, country):
                leads[(country, row["source_ref"])] = row
        if page < last_page:
            queue.append((country, page + 1))
    if last_error and not successful_pages:
        raise last_error
    next_cursor = json.dumps(list(queue), separators=(",", ":")) if queue else ""
    return list(leads.values()), next_cursor, not queue
