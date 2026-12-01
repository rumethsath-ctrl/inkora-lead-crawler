"""Published lodging establishment websites from Turismo de Portugal's RNET."""

import json
import re
from datetime import date
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from overture_source import public_website


API = "https://geo.turismodeportugal.pt/server/rest/services/TDP/OpenData_ETExistentes/MapServer/0/query"
DATASET = "https://dados.gov.pt/en/datasets/empreendimentos-turisticos-existentes-6"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
ATTRIBUTION = "Turismo de Portugal, I.P., Empreendimentos Turísticos Existentes (RNET)."
FIELDS = "OBJECTID,NrRNET,Denominacao,TipologiaET,Website,Concelho,Distrito"
PAGE_SIZE = 100
MAX_RESPONSE = 256_000
OBJECT_ID = re.compile(r"[1-9][0-9]{0,18}")
REGISTRY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ./_-]{0,49}")
HOTEL_TYPES = {
    "EstabelecimentoHoteleiro", "EstabelecimentosHoteleiros", "Hoteis", "Hotel",
    "HotelApartamento", "HoteisApartamentos", "Pousada", "Pousadas",
}
DIRECTORIES = (
    "agoda.com", "airbnb.com", "booking.com", "expedia.com", "hotels.com", "hotelscombined.com",
    "trivago.com", "trivago.pt", "trip.com", "turismodeportugal.pt", "vrbo.com",
)


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get_page(after):
    query = urlencode({
        "f": "json",
        "where": f"OBJECTID > {after} AND Website IS NOT NULL",
        "outFields": FIELDS,
        "orderByFields": "OBJECTID ASC",
        "resultOffset": 0,
        "resultRecordCount": PAGE_SIZE,
        "returnGeometry": "false",
    })
    request = Request(f"{API}?{query}", headers={
        "Accept": "application/json",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with build_opener(_RejectRedirects()).open(request, timeout=20) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Portugal RNET page exceeds the response size limit")
    return json.loads(raw)


def _text(row, key):
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def _business_website(value):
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


def portugal_rnet_leads(cursor, fetch=_get_page, today=None):
    """Read one ordered page of registered lodging websites and its next object ID."""
    if not isinstance(cursor, str) or (cursor and not OBJECT_ID.fullmatch(cursor)):
        raise ValueError("Invalid Portugal RNET object cursor")
    previous = int(cursor or "0")
    page = fetch(previous)
    if not isinstance(page, dict) or "error" in page:
        raise ValueError("Portugal RNET query failed")
    features = page.get("features")
    more = page.get("exceededTransferLimit", False)
    if not isinstance(features, list) or len(features) > PAGE_SIZE or type(more) is not bool or (more and not features):
        raise ValueError("Malformed Portugal RNET feature page")

    leads = []
    accessed = (today or date.today()).isoformat()
    for feature in features:
        row = feature.get("attributes") if isinstance(feature, dict) else None
        if not isinstance(row, dict):
            raise ValueError("Malformed Portugal RNET feature")
        identifier = row.get("OBJECTID")
        if type(identifier) is not int or identifier <= previous or not OBJECT_ID.fullmatch(str(identifier)):
            raise ValueError("Portugal RNET object IDs are missing or unordered")
        previous = identifier
        name = _text(row, "Denominacao")
        municipality = _text(row, "Concelho")
        lodging_type = _text(row, "TipologiaET")
        registry_id = _text(row, "NrRNET")
        website = _business_website(_text(row, "Website"))
        if not name or not municipality or not website or not REGISTRY_ID.fullmatch(registry_id):
            continue
        leads.append({
            "business_name": name[:160], "country": "PT", "city": municipality[:80],
            "region": _text(row, "Distrito")[:80], "website": website,
            "industry": "Hotels" if lodging_type in HOTEL_TYPES else "Tourist Accommodation",
            "source_ref": f"{API}?f=json&objectIds={identifier}&outFields={FIELDS}&returnGeometry=false",
            "signals": {
                "source_license": LICENSE,
                "source_attribution": f"{ATTRIBUTION} {DATASET} Fields selected and normalized by INKORA. Accessed {accessed}.",
                "source_record_id": registry_id,
                "source_business_type": lodging_type[:50],
            },
        })

    done = not more and len(features) < PAGE_SIZE
    return leads, "" if done else str(previous), done
