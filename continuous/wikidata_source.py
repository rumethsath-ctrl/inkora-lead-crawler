"""Public business website discovery through Wikimedia's Wikidata Query Service."""

import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from official_world_source import _public_website

ENDPOINT = "https://query-next.wikidata.org/sparql"
ITEM_URL = "https://www.wikidata.org/wiki/"
LICENSE = "https://creativecommons.org/publicdomain/zero/1.0/"
ATTRIBUTION = "Wikidata contributors, official website (P856) and instance of (P31), CC0"
COUNTRY_DATA = Path(__file__).with_name("wikidata_countries.json")
PRIORITY = ("LK", "IN", "SG", "DE", "ZA", "JP", "FR", "NL", "NZ", "BR", "US", "CA", "AU", "GB", "AE")
INDUSTRIES = {"Q16917": "Hospitals", "Q27686": "Hotels", "Q11707": "Restaurants", "Q30022": "Cafés"}
LANGUAGES = "en,mul,ar,bn,de,es,fa,fr,he,hi,id,it,ja,ko,ms,nl,pl,pt,ru,si,sw,ta,th,tr,uk,ur,vi,zh"
QID = re.compile(r"Q[1-9][0-9]{0,14}")
ITEM = re.compile(r"https?://www\.wikidata\.org/entity/(Q[1-9][0-9]{0,14})")
COUNTRY = re.compile(r"[A-Z]{2}")
PAGE_SIZE = 25
COUNTRIES_PER_REQUEST = 4
MAX_BYTES = 400_000
DIRECTORY_DOMAINS = (
    "agoda.com", "airbnb.com", "booking.com", "expedia.com", "hotels.com",
    "tripadvisor.com", "wikidata.org", "wikimedia.org", "wikipedia.org", "yelp.com",
)


@lru_cache(maxsize=1)
def _country_items():
    # Current ISO codes from datasets/country-list, joined to Wikidata P297.
    # Cyprus and Antarctica use their geographic items Q229 and Q51.
    # The Dutch market uses Q55, the item attached to businesses in the Netherlands.
    data = json.loads(COUNTRY_DATA.read_text(encoding="utf-8-sig"))
    if (not isinstance(data, dict) or len(data) != 249
            or any(not COUNTRY.fullmatch(code) or not QID.fullmatch(item) for code, item in data.items())):
        raise ValueError("Invalid Wikidata country mapping")
    return {code: data[code] for code in (*PRIORITY, *sorted(set(data) - set(PRIORITY)))}


def _subquery(code, nation, after):
    classes = " ".join(f"wd:{item}" for item in INDUSTRIES)
    continuation = f'FILTER(STR(?item) > "http://www.wikidata.org/entity/{after}")' if after else ""
    return f"""
    {{
      SELECT ?item ("{code}" AS ?market) (MIN(STR(?kind)) AS ?category)
        (MIN(STR(?page)) AS ?website) (SAMPLE(?locality) AS ?nearby) WHERE {{
        VALUES ?kind {{ {classes} }}
        ?item wdt:P17 wd:{nation}; wdt:P31 ?kind; wdt:P856 ?page .
        OPTIONAL {{ ?item wdt:P131 ?locality . }}
        FILTER NOT EXISTS {{ ?item wdt:P576 ?dissolved . }}
        {continuation}
      }}
      GROUP BY ?item
      ORDER BY STR(?item)
      LIMIT {PAGE_SIZE + 1}
    }}
    """


def _fetch(selected):
    branches = " UNION ".join(_subquery(code, nation, after) for code, nation, after in selected)
    query = f"""
      SELECT ?item ?market ?category ?website ?name ?city WHERE {{
        {{ {branches} }}
        SERVICE wikibase:label {{
          bd:serviceParam wikibase:language "{LANGUAGES}" .
          ?item rdfs:label ?name .
          ?nearby rdfs:label ?city .
        }}
      }}
      ORDER BY ?market STR(?item)
    """
    req = Request(ENDPOINT, data=urlencode({"query": query, "timeout": "18s"}).encode("utf-8"), headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/sparql-results+json",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with urlopen(req, timeout=23) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("Wikidata response exceeded the byte limit")
    return json.loads(body)["results"]["bindings"]


def _value(row, key):
    field = row.get(key)
    value = field.get("value") if isinstance(field, dict) else None
    return value.strip() if isinstance(value, str) else ""


def _lead(row, code, item):
    category = ITEM.fullmatch(_value(row, "category"))
    industry = INDUSTRIES.get(category[1]) if category else None
    name = _value(row, "name")
    website = _public_website(_value(row, "website"))
    if not (name and industry and website) or QID.fullmatch(name) or len(website) > 300:
        return None
    host = urlsplit(website).hostname
    if any(host == domain or host.endswith("." + domain) for domain in DIRECTORY_DOMAINS):
        return None
    city = _value(row, "city")
    return {
        "business_name": name[:160],
        "country": code,
        "city": "" if QID.fullmatch(city) else city[:80],
        "industry": industry,
        "website": website,
        "source_ref": ITEM_URL + item,
        "signals": {
            "source_attribution": ATTRIBUTION,
            "source_license": LICENSE,
            "qualification_source": "Wikidata official website and country",
        },
    }


def _position(cursor, nations):
    if not cursor:
        return 0, dict.fromkeys(nations, "")
    data = json.loads(cursor)
    index, pending = data["index"], data["pending"]
    if (type(index) is not int or not 0 <= index < len(nations) or not isinstance(pending, dict) or not pending
            or any(code not in nations or not isinstance(after, str) or (after and not QID.fullmatch(after))
                   for code, after in pending.items())):
        raise ValueError("Invalid Wikidata cursor")
    return index, pending


def wikidata_leads(cursor, fetch=_fetch):
    """Read a bounded round-robin page across active ISO countries and territories."""
    nations = _country_items()
    order = tuple(nations)
    index, pending = _position(cursor, nations)
    selected = []
    for _ in order:
        code = order[index]
        index = (index + 1) % len(order)
        if code in pending:
            selected.append((code, nations[code], pending[code]))
            if len(selected) == COUNTRIES_PER_REQUEST:
                break

    by_country = {code: {} for code, _, _ in selected}
    bindings = fetch(selected)
    if not isinstance(bindings, list) or len(bindings) > len(selected) * (PAGE_SIZE + 1):
        raise ValueError("Invalid Wikidata results")
    for row in bindings:
        if not isinstance(row, dict):
            raise ValueError("Invalid Wikidata result row")
        code = _value(row, "market")
        identified = ITEM.fullmatch(_value(row, "item"))
        if (code not in by_country or not identified or (pending[code] and identified[1] <= pending[code])
                or identified[1] in by_country[code] or len(by_country[code]) >= PAGE_SIZE + 1):
            raise ValueError("Unexpected Wikidata country or item")
        by_country[code][identified[1]] = row

    leads = []
    for code, rows in by_country.items():
        items = sorted(rows)
        for item in items[:PAGE_SIZE]:
            if lead := _lead(rows[item], code, item):
                leads.append(lead)
        if len(items) > PAGE_SIZE:
            pending[code] = items[PAGE_SIZE - 1]
        else:
            del pending[code]
    return leads, json.dumps({"index": index, "pending": pending}, separators=(",", ":")) if pending else "", not pending
