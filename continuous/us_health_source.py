"""Hospital organizations published in Indiana's open HIFLD snapshot."""

import json
from collections.abc import Callable
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

LAYER = "https://gisdata.in.gov/server/rest/services/Hosted/Hospitals_2023/FeatureServer/0"
ATTRIBUTION = "Indiana Geographic Information Office, Hospital Locations 2023 (HIFLD Open)"
OBJECT_ID = "objectid_1"
PAGE_SIZE = 100
MAX_BYTES = 512 * 1024

JsonFetch = Callable[[str], dict]


def _fetch(url: str) -> dict:
    with urlopen(url, timeout=25) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Indiana hospital response exceeds the size limit")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Indiana hospital response is not an object")
    return payload


def _website(value: object) -> str:
    if not isinstance(value, str):
        return ""
    website = value.strip()
    if not website or any(character.isspace() for character in website):
        return ""
    if "://" not in website:
        website = f"https://{website}"
    try:
        parsed = urlsplit(website)
        hostname = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return ""
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username is not None
        or port not in {None, 80, 443}
        or "." not in hostname.rstrip(".")
        or hostname.endswith((".local", ".localhost", ".invalid", ".test", ".example"))
    ):
        return ""
    return website


def us_indiana_hospitals(cursor: str, fetch: JsonFetch = _fetch) -> tuple[list[dict], str, bool]:
    """Read one page and return its leads, next object ID, and continuation flag."""
    if cursor and (len(cursor) > 10 or not cursor.isascii() or not cursor.isdecimal()):
        raise ValueError("Indiana hospital cursor must be an ArcGIS object ID")
    after = int(cursor or "0")
    query = urlencode(
        {
            "where": f"{OBJECT_ID} > {after} AND state = 'IN' AND status = 'OPEN' AND website IS NOT NULL",
            "outFields": f"{OBJECT_ID},name,city,state,status,website",
            "returnGeometry": "false",
            "orderByFields": f"{OBJECT_ID} ASC",
            "resultRecordCount": PAGE_SIZE,
            "f": "json",
        }
    )
    payload = fetch(f"{LAYER}/query?{query}")
    features = payload.get("features")
    if payload.get("error") or not isinstance(features, list) or len(features) > PAGE_SIZE:
        raise ValueError("Indiana hospital response is missing a valid ArcGIS feature page")
    if payload.get("objectIdFieldName", OBJECT_ID) != OBJECT_ID:
        raise ValueError("Indiana hospital response changed its ArcGIS object ID field")

    rows = []
    for feature in features:
        attributes = feature.get("attributes") if isinstance(feature, dict) else None
        if not isinstance(attributes, dict):
            raise ValueError("Indiana hospital feature is missing its attributes")
        object_id = attributes.get(OBJECT_ID)
        if type(object_id) is not int or object_id <= after:
            raise ValueError("Indiana hospital page contains an unordered ArcGIS object ID")
        after = object_id
        name = attributes.get("name")
        city = attributes.get("city")
        website = _website(attributes.get("website"))
        if (
            attributes.get("state") != "IN"
            or attributes.get("status") != "OPEN"
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(city, str)
            or not city.strip()
            or not website
        ):
            continue
        rows.append(
            {
                "business_name": name.strip(),
                "country": "US",
                "region": "IN",
                "city": city.strip(),
                "industry": "Hospitals",
                "website": website,
                "source_ref": f"{LAYER}/{object_id}",
                "source_attribution": ATTRIBUTION,
            }
        )

    more = payload.get("exceededTransferLimit") is True or len(features) == PAGE_SIZE
    if more and not features:
        raise ValueError("Indiana hospital response cannot advance past an empty page")
    return rows, str(after), more
