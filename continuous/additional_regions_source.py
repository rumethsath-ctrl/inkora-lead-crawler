"""Read hotel websites from the Generalitat Valenciana tourism register."""

import json
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from official_world_source import _public_website


SOURCE = "https://datos.gob.es/es/catalogo/a10002983-datos-de-turismo-sobre-hoteles-en-la-comunidad-valenciana"
DATA_URL = (
    "https://dadesobertes.gva.es/dataset/247d0314-ecb0-4d25-a0f3-bd3d977fc911/"
    "resource/71d330c9-85e9-4ad5-94b6-95a07e6c2d51/download/listarthoteles_20260317.json"
)
LICENSE = "https://opendefinition.org/licenses/cc-by/"
ATTRIBUTION = "Generalitat Valenciana, Tourism Register of the Valencian Community, via datos.gob.es"
PAGE_SIZE = 100
MAX_RESPONSE = 7_000_000
REGISTRATION = re.compile(r"[A-Za-z0-9 ./_-]{1,64}")
INTERMEDIARIES = ("agoda.com", "airbnb.com", "booking.com", "expedia.com", "tripadvisor.com", "trivago.com")


def _fetch():
    request = Request(DATA_URL, headers={"Accept": "application/json", "User-Agent": "INKORA Lead Research (+https://inkora-desk.vercel.app/)"})
    with urlopen(request, timeout=35) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Valencia tourism response exceeded its size limit")
    records = json.loads(raw)
    if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
        raise ValueError("Unexpected Valencia tourism dataset format")
    return records


def _text(record, key):
    value = record.get(key)
    return value.strip() if isinstance(value, str) else ""


def _lead(record):
    registration = _text(record, "signatura")
    name = _text(record, "nombre")
    city = _text(record, "localidad")
    region = _text(record, "provincia")
    website = _public_website(_text(record, "web"))
    if (_text(record, "estado").casefold() != "alta" or not REGISTRATION.fullmatch(registration)
            or not name or not city or not website or len(website) > 300):
        return None
    host = urlsplit(website).hostname or ""
    if any(host == domain or host.endswith("." + domain) for domain in INTERMEDIARIES):
        return None
    return {
        "business_name": name[:160], "country": "ES", "city": city[:80], "region": region[:80],
        "industry": "Hotels and accommodation", "website": website, "source_ref": SOURCE,
        "signals": {"source_attribution": ATTRIBUTION, "source_license": LICENSE,
                    "qualification_source": f"Valencia tourism registration {registration}"},
    }


def additional_region_leads(cursor, fetch=_fetch):
    """Return up to one page of active hotel listings after a registration ID."""
    if cursor and (not isinstance(cursor, str) or not REGISTRATION.fullmatch(cursor)):
        raise ValueError("Invalid Valencia tourism cursor")
    rows = {}
    for record in fetch():
        identifier = _text(record, "signatura")
        if identifier > (cursor or "") and identifier not in rows:
            if lead := _lead(record):
                rows[identifier] = lead
    keys = sorted(rows)[:PAGE_SIZE + 1]
    more = len(keys) > PAGE_SIZE
    page = keys[:PAGE_SIZE]
    return [rows[key] for key in page], page[-1] if more else "", not more
