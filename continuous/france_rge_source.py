"""Read published websites of qualified HVAC businesses from France's ADEME RGE register."""

import json
import re
from datetime import date
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from overture_source import public_website


API = "https://data.ademe.fr/data-fair/api/v1/datasets/liste-des-entreprises-rge-2/lines"
CANONICAL_API_PATH = "/data-fair/api/v1/datasets/6x4i1u8yqh1sfhis83l1gw6f/lines"
LICENCE = "https://www.data.gouv.fr/pages/legal/licences/etalab-2-0"
ATTRIBUTION = "ADEME, Liste des entreprises RGE"
FIELDS = "siret,nom_entreprise,code_postal,commune,site_internet,domaine,lien_date_debut,lien_date_fin"
PAGE_SIZE = 100
MAX_RESPONSE = 1_000_000
SIRET = re.compile(r"[0-9]{14}")
POSTCODE = re.compile(r"[0-9]{5}")
# Data Fair quotes string sort keys inside the comma-delimited after token.
CURSOR = re.compile(r'[A-Za-z0-9_+/=,."-]{1,1024}')
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
HVAC_DOMAINS = (
    "Pompe à chaleur : chauffage",
    "Chauffe-Eau Thermodynamique",
    "Ventilation mécanique",
    "Chaudière condensation ou micro-cogénération gaz ou fioul",
    "Chaudière bois",
    "Chauffage et/ou eau chaude solaire",
    "Forage géothermique",
)
OVERSEAS_COUNTRIES = {
    "971": "GP", "972": "MQ", "973": "GF", "974": "RE", "975": "PM",
    "976": "YT", "986": "WF", "987": "PF", "988": "NC",
}
SPECIAL_POSTCODES = {"97133": "BL", "97150": "MF"}
INTERMEDIARIES = (
    "ademe.fr", "annuaire-entreprises.data.gouv.fr", "data.gouv.fr",
    "facebook.com", "faire.gouv.fr", "france-renov.gouv.fr", "helloartisan.com",
    "houzz.fr", "instagram.com", "linkedin.com", "pagesjaunes.fr",
    "pappers.fr", "qualibat.com", "qualit-enr.org", "societe.com",
    "tiktok.com", "travaux.com", "twitter.com", "x.com", "youtube.com",
)


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get_page(cursor):
    query = {
        "size": PAGE_SIZE,
        "sort": "siret,_i",
        "select": FIELDS,
        "site_internet_exists": "true",
        "domaine_in": ",".join(HVAC_DOMAINS),
    }
    if cursor:
        query["after"] = cursor
    request = Request(f"{API}?{urlencode(query)}", headers={
        "Accept": "application/json",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with build_opener(_RejectRedirects()).open(request, timeout=20) as response:
        body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise ValueError("ADEME RGE response exceeded its size limit")
    return json.loads(body)


def _next_cursor(value):
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("Invalid ADEME RGE continuation link")
    url = urlsplit(value)
    api = urlsplit(API)
    if ((url.scheme, url.netloc) != (api.scheme, api.netloc)
            or url.path not in (api.path, CANONICAL_API_PATH) or url.fragment):
        raise ValueError("ADEME RGE continuation link changed endpoint")
    values = parse_qs(url.query, max_num_fields=24).get("after", [])
    if len(values) != 1 or not CURSOR.fullmatch(values[0]):
        raise ValueError("Invalid ADEME RGE continuation cursor")
    return values[0]


def _text(row, key):
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def _date(value):
    if DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _country(postcode):
    if postcode in SPECIAL_POSTCODES:
        return SPECIAL_POSTCODES[postcode]
    if postcode[:3] in OVERSEAS_COUNTRIES:
        return OVERSEAS_COUNTRIES[postcode[:3]]
    return "FR" if 1 <= int(postcode[:2]) <= 95 else ""


def _lead(row, today):
    identifier = _text(row, "siret")
    name = _text(row, "nom_entreprise")
    city = _text(row, "commune")
    postcode = _text(row, "code_postal")
    website = _text(row, "site_internet")
    start = _date(_text(row, "lien_date_debut"))
    end = _date(_text(row, "lien_date_fin"))
    domains = row.get("domaine")
    if isinstance(domains, str):
        domains = domains.split(";")
    if (not SIRET.fullmatch(identifier) or not name or not city or not POSTCODE.fullmatch(postcode)
            or not website or not start or not end or not start <= today <= end
            or not isinstance(domains, list)
            or not any(isinstance(domain, str) and domain.strip() in HVAC_DOMAINS for domain in domains)):
        return None

    country = _country(postcode)
    if not country:
        return None
    if "://" not in website:
        website = "https://" + website
    website = public_website([website])
    host = urlsplit(website).hostname
    if (not host or len(website) > 300 or urlsplit(website).port is not None
            or any(host == site or host.endswith("." + site) for site in INTERMEDIARIES)):
        return None

    start_label, end_label = start.isoformat(), end.isoformat()
    return {
        "business_name": name[:160], "country": country, "city": city[:80], "postcode": postcode,
        "industry": "HVAC & Plumbing", "website": website, "source_record_id": identifier,
        "source_ref": f"{API}?{urlencode({'siret_eq': identifier, 'select': FIELDS})}",
        "signals": {
            "source_license": LICENCE,
            "source_attribution": f"{ATTRIBUTION}. Published qualification: {start_label} to {end_label}.",
            "source_record_id": identifier,
            "source_qualification_start": start_label,
            "source_qualification_end": end_label,
        },
    }


def france_rge_leads(cursor, fetch=_get_page, today=None):
    """Read a bounded page, preserving the API's deep-pagination cursor."""
    if not isinstance(cursor, str) or (cursor and not CURSOR.fullmatch(cursor)):
        raise ValueError("Invalid ADEME RGE page cursor")
    response = fetch(cursor)
    rows = response.get("results") if isinstance(response, dict) else None
    if not isinstance(rows, list) or len(rows) > PAGE_SIZE or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Invalid ADEME RGE results")
    following = _next_cursor(response.get("next"))
    if following and (following == cursor or not rows):
        raise ValueError("ADEME RGE continuation did not advance")
    today = today if today is not None else date.today()
    businesses = {}
    for row in rows:
        lead = _lead(row, today)
        if lead:
            identifier = lead["source_record_id"]
            previous = businesses.get(identifier)
            if not previous or lead["signals"]["source_qualification_end"] > previous["signals"]["source_qualification_end"]:
                businesses[identifier] = lead
    return list(businesses.values()), following, not following
