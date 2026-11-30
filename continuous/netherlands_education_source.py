"""Read publicly listed school websites from the Dutch government DUO directory."""

import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from overture_source import public_website


API = "https://onderwijsdata.duo.nl/api/3/action/datastore_search"
LICENCE = "https://creativecommons.org/licenses/by/4.0/"
USER_AGENT = "INKORA Lead Research (+https://inkora-desk.vercel.app/)"
RESOURCES = (
    ("dcc9c9a5-6d01-410b-967f-810557588ba4", "primary"),
    ("5187f8d5-ff9c-4284-8e06-4311f0354956", "secondary"),
)
FIELDS = (
    "_id", "INSTELLINGSCODE", "VESTIGINGSCODE", "VESTIGINGSNAAM", "PLAATSNAAM",
    "PROVINCIE", "TELEFOONNUMMER", "INTERNETADRES",
)
PAGE_SIZE = 250
MAX_BYTES = 1_000_000
CURSOR = re.compile(r"([01]):(0|[1-9][0-9]{0,4})")
PHONE = re.compile(r"\+?[0-9][0-9() .-]{6,23}")


def _text(row, key):
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def _lead(row, resource, sector):
    institution = _text(row, "INSTELLINGSCODE")
    branch = _text(row, "VESTIGINGSCODE")
    name = _text(row, "VESTIGINGSNAAM")
    city = _text(row, "PLAATSNAAM")
    website = _text(row, "INTERNETADRES")
    if not re.fullmatch(r"[A-Z0-9]{4}", institution) or not re.fullmatch(r"[A-Z0-9]{6}", branch):
        return None
    if not name or not city or not website:
        return None
    if "://" not in website:
        website = "https://" + website
    website = public_website([website])
    if not website or len(website) > 300:
        return None

    phone = _text(row, "TELEFOONNUMMER")
    return {
        "business_name": name[:160],
        "country": "NL",
        "city": city[:80],
        "region": _text(row, "PROVINCIE")[:80],
        "industry": "Education",
        "website": website,
        "phone": phone if PHONE.fullmatch(phone) else "",
        "source_ref": API + "?" + urlencode({
            "resource_id": resource,
            "filters": json.dumps({"INSTELLINGSCODE": institution, "VESTIGINGSCODE": branch},
                                  separators=(",", ":")),
            "fields": ",".join(FIELDS),
            "limit": 1,
        }),
        "signals": {
            "source_license": LICENCE,
            "source_attribution": f"Dienst Uitvoering Onderwijs (DUO), {sector} school establishments from RIO",
        },
    }


def netherlands_education_leads(cursor):
    """Return one ordered page across the two monthly public DUO resources."""
    match = CURSOR.fullmatch(cursor) if isinstance(cursor, str) else None
    if cursor != "" and match is None:
        raise ValueError("Invalid DUO school directory cursor")
    resource_index, offset = map(int, match.groups()) if match else (0, 0)
    resource, sector = RESOURCES[resource_index]
    query = urlencode({
        "resource_id": resource, "fields": ",".join(FIELDS),
        "sort": "_id asc", "offset": offset, "limit": PAGE_SIZE,
    })
    request = Request(API + "?" + query, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with urlopen(request, timeout=20) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("DUO school directory response exceeded the byte limit")

    payload = json.loads(raw)
    result = payload.get("result") if isinstance(payload, dict) and payload.get("success") is True else None
    if not isinstance(result, dict) or result.get("resource_id") != resource:
        raise ValueError("Invalid DUO school directory response")
    rows, total = result.get("records"), result.get("total")
    if type(total) is not int or not 0 <= total <= 99_999 or not isinstance(rows, list):
        raise ValueError("Invalid DUO school directory page")
    expected = min(PAGE_SIZE, max(0, total - offset))
    if len(rows) != expected:
        raise ValueError("Incomplete DUO school directory page")
    ids = [row.get("_id") if isinstance(row, dict) else None for row in rows]
    if any(type(row_id) is not int or row_id < 1 for row_id in ids) or any(
        previous >= current for previous, current in zip(ids, ids[1:])
    ):
        raise ValueError("Unordered DUO school directory page")

    leads = [lead for row in rows if (lead := _lead(row, resource, sector)) is not None]
    if offset + len(rows) < total:
        return leads, f"{resource_index}:{offset + len(rows)}", False
    if resource_index + 1 < len(RESOURCES):
        return leads, f"{resource_index + 1}:0", False
    return leads, "", True
