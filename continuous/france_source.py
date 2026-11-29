"""Discover private establishments in the French Ministry of Education directory."""

import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from overture_source import public_website


DATASET = "https://data.education.gouv.fr/explore/dataset/fr-en-annuaire-education/"
API = "https://data.education.gouv.fr/api/explore/v2.1/catalog/datasets/fr-en-annuaire-education/records"
LICENCE = "https://www.data.gouv.fr/pages/legal/licences/etalab-2-0"
ATTRIBUTION = "Ministère de l’Éducation nationale (DNE), Annuaire de l’éducation"
USER_AGENT = "INKORA Lead Research (+https://inkora-desk.vercel.app/)"
PAGE_SIZE = 50
MAX_OFFSET = 10_000
MAX_BYTES = 1_000_000
FIELDS = (
    "identifiant_de_l_etablissement,nom_etablissement,type_etablissement,statut_public_prive,"
    "nom_commune,libelle_region,code_departement,web,date_maj_ligne,etat"
)
OVERSEAS_COUNTRIES = {
    "971": "GP", "972": "MQ", "973": "GF", "974": "RE", "975": "PM", "976": "YT",
    "977": "BL", "978": "MF", "986": "WF", "987": "PF", "988": "NC",
}
UAI = re.compile(r"[0-9]{7}[A-Z]")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _text(row, key):
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def _country(department):
    if department in OVERSEAS_COUNTRIES:
        return OVERSEAS_COUNTRIES[department]
    mainland = department.removeprefix("0") if len(department) == 3 else department
    if mainland in {"2A", "2B"} or (
        len(mainland) == 2 and mainland.isascii() and mainland.isdecimal() and 1 <= int(mainland) <= 95
    ):
        return "FR"
    return ""


def _lead(row):
    if not isinstance(row, dict) or row.get("etat") != "OUVERT" or row.get("statut_public_prive") != "Privé":
        return None
    identifier = _text(row, "identifiant_de_l_etablissement")
    name = _text(row, "nom_etablissement")
    city = _text(row, "nom_commune")
    country = _country(_text(row, "code_departement"))
    site = _text(row, "web")
    if not UAI.fullmatch(identifier) or not name or not city or not country or not site:
        return None
    if "://" not in site:
        site = "https://" + site
    site = public_website([site])
    if not site or len(site) > 300:
        return None
    updated = _text(row, "date_maj_ligne")[:10]
    if not ISO_DATE.fullmatch(updated):
        updated = ""
    attribution = f"{ATTRIBUTION}. Record updated {updated}." if updated else ATTRIBUTION
    kind = _text(row, "type_etablissement")
    industry = "Medico-social services" if kind == "Médico-social" else "Private education"
    return {
        "business_name": name[:160],
        "website": site,
        "industry": industry,
        "country": country,
        "city": city[:80],
        "region": _text(row, "libelle_region")[:80],
        "source_ref": f"{DATASET}table/?{urlencode({'q': identifier})}",
        "signals": {"source_license": LICENCE, "source_attribution": attribution},
    }


def france_leads(cursor):
    """Return one page ordered by the official establishment identifier."""
    if cursor and not re.fullmatch(r"[1-9][0-9]{0,3}", cursor):
        raise ValueError("Invalid France education directory offset")
    offset = int(cursor or 0)
    query = {
        "select": FIELDS,
        "where": "web IS NOT NULL AND statut_public_prive = 'Privé' AND etat = 'OUVERT'",
        "order_by": "identifiant_de_l_etablissement ASC",
        "offset": offset,
        "limit": PAGE_SIZE,
    }
    req = Request(API + "?" + urlencode(query), headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with urlopen(req, timeout=20) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("France education directory response exceeded the byte limit")
    data = json.loads(raw)
    total, rows = data.get("total_count"), data.get("results")
    if type(total) is not int or total < 0 or not isinstance(rows, list) or len(rows) > PAGE_SIZE:
        raise ValueError("Invalid France education directory results")
    if total > MAX_OFFSET:
        raise ValueError("France education directory search must be narrowed to stay within the offset limit")
    if not rows and offset < total:
        raise ValueError("France education directory page was unexpectedly empty")
    following = offset + len(rows)
    done = following >= total
    return [lead for row in rows if (lead := _lead(row))], "" if done else str(following), done
