"""Read hotel, restaurant and café websites from the French DATAtourisme exports."""

import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from overture_source import public_website


API = "https://tabular-api.data.gouv.fr/api/resources"
LICENCE = "https://www.data.gouv.fr/pages/legal/licences/etalab-2-0"
USER_AGENT = "INKORA Lead Research (+https://inkora-desk.vercel.app/)"
PAGE_SIZE = 200
MAX_BYTES = 2_000_000

# Stable resource identifiers from the ADN Tourisme dataset on data.gouv.fr.
REGIONS = (
    ("FR", "Île-de-France", "b31a1eca-f2ff-495a-9b67-7c0bc281ea57"),
    ("FR", "Provence-Alpes-Côte d’Azur", "83a1f131-9e23-4c3b-b1c6-e58f33fe7b80"),
    ("FR", "Auvergne-Rhône-Alpes", "5b3c2cee-44b7-48bd-b4e8-439a03ff6cd2"),
    ("FR", "Occitanie", "0c463ef6-c00a-48e2-b50a-d17cfe998b84"),
    ("FR", "Nouvelle-Aquitaine", "734a4e86-d571-48f6-bdc0-596914066606"),
    ("FR", "Grand Est", "59956d74-969b-4c42-8ea4-9348f6a70f7a"),
    ("FR", "Bretagne", "ab746af8-d21a-42d1-acae-fdfb2e52ecd5"),
    ("FR", "Normandie", "cb1ebc9c-73fb-43e8-9386-a7b3cf83a642"),
    ("FR", "Pays de la Loire", "56d437a7-eb0c-4c31-9138-539be94bc490"),
    ("FR", "Hauts-de-France", "838b6af3-74e5-4d51-873d-d359af3f1855"),
    ("FR", "Bourgogne-Franche-Comté", "d92f0184-e9cb-4bc9-81b0-b43fbcf2a0d2"),
    ("FR", "Centre-Val de Loire", "6063e108-f8bd-4541-ba67-a5cadac804fb"),
    ("FR", "Corse", "2aefffc5-42f5-4e68-ba85-ba19c13fcb4c"),
    ("RE", "La Réunion", "2b52bb1f-8676-43f2-b883-f673e7015ed9"),
    ("MQ", "Martinique", "4f95a530-d106-4ecd-aa39-1b9d639ee45c"),
    ("GP", "Guadeloupe", "f73506d6-a336-4743-827b-64a39d891158"),
)
SECTORS = tuple((country, region, resource, category)
                for country, region, resource in REGIONS
                for category in ("Hotel", "FoodEstablishment"))
CATEGORIES = "Categories_de_POI"
CONTACTS = "Contacts_du_POI"
MUNICIPALITY = "Code_postal_et_commune"
NAME = "Nom_du_POI"
REFERENCE = "URI_ID_du_POI"
UPDATED = "Date_de_mise_a_jour"
CREATOR = "Createur_de_la_donnee"
COLUMNS = (REFERENCE, NAME, CATEGORIES, CONTACTS, MUNICIPALITY, UPDATED, CREATOR)
PREFIXES = ("https://www.datatourisme.fr/ontology/core#", "http://schema.org/", "https://schema.org/")
FOOD_CLASSES = frozenset((
    "Restaurant", "FastFoodRestaurant", "CafeOrTeahouse", "CafeOrCoffeeShop",
    "BoatRestaurant", "BrasserieOrTavern", "FarmhouseInn", "GourmetRestaurant",
    "SelfServiceCafeteria", "MountainRestaurant",
))
POI_URL = re.compile(
    r"https://data\.datatourisme(?:\.gouv)?\.fr/[0-9]{1,8}/"
    r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
)
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _text(row, key):
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def _lead(row, country, region, category):
    types = {
        value[len(prefix):]
        for value in _text(row, CATEGORIES).split("|")
        for prefix in PREFIXES
        if value.startswith(prefix)
    }
    is_hotel = bool(types & {"Hotel", "HotelRestaurant"})
    if category == "Hotel":
        if not is_hotel:
            return None
        industry = "Hotels"
    else:
        if is_hotel or not types & FOOD_CLASSES:
            return None
        industry = "Restaurants & Cafés"

    reference = _text(row, REFERENCE)
    name = _text(row, NAME)
    city = _text(row, MUNICIPALITY).split("|", 1)[0].partition("#")[2].strip()
    website = public_website(re.split(r"[|#]|<>", _text(row, CONTACTS)))
    if not (POI_URL.fullmatch(reference) and name and city and website and len(website) <= 300):
        return None

    creator = _text(row, CREATOR)
    updated = _text(row, UPDATED)[:10]
    if not DATE.fullmatch(updated):
        return None
    attribution = "ADN Tourisme, DATAtourisme"
    if creator:
        attribution += f" / {creator[:110]}"
    attribution += f" ({updated})"
    return {
        "business_name": name[:160],
        "country": country,
        "region": region,
        "city": city[:80],
        "industry": industry,
        "website": website,
        "source_ref": reference,
        "signals": {"source_license": LICENCE, "source_attribution": attribution},
    }


def _fetch(resource, category, after):
    query = {
        "page_size": PAGE_SIZE,
        "columns": ",".join(COLUMNS),
        f"{CONTACTS}__contains": "http",
        f"{REFERENCE}__sort": "asc",
    }
    if category == "Hotel":
        query[f"{CATEGORIES}__contains"] = category
    else:
        filters = ",".join(f"{CATEGORIES}__contains.{kind}" for kind in sorted(FOOD_CLASSES))
        query["or"] = f"({filters})"
    if after:
        query[f"{REFERENCE}__strictly_greater"] = after
    request = Request(f"{API}/{resource}/data/?{urlencode(query)}",
                      headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    with urlopen(request, timeout=20) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("DATAtourisme response exceeded its byte limit")
    return json.loads(raw)


def datatourisme_leads(cursor, fetch=None):
    """Return one bounded batch, rotating region and sector without losing their positions."""
    if cursor:
        if not isinstance(cursor, str) or len(cursor) > 7_000:
            raise ValueError("Invalid DATAtourisme cursor")
        current, positions = json.loads(cursor)
        if (type(current) is not int or not 0 <= current < len(SECTORS)
                or not isinstance(positions, list) or len(positions) != len(SECTORS)
                or any(value is not None and
                       (not isinstance(value, str) or value and not POI_URL.fullmatch(value))
                       for value in positions)
                or positions[current] is None):
            raise ValueError("Invalid DATAtourisme cursor")
    else:
        current, positions = 0, [""] * len(SECTORS)

    country, region, resource, category = SECTORS[current]
    after = positions[current]
    payload = (fetch or _fetch)(resource, category, after)
    rows = payload.get("data") if isinstance(payload, dict) else None
    meta = payload.get("meta") if isinstance(payload, dict) else None
    total = meta.get("total") if isinstance(meta, dict) else None
    if (type(total) is not int or total < 0 or not isinstance(rows, list)
            or len(rows) != min(total, PAGE_SIZE) or any(not isinstance(row, dict) for row in rows)):
        raise ValueError("Invalid DATAtourisme page")

    references = [_text(row, REFERENCE) for row in rows]
    if (
        references != sorted(references)
        or any(ref <= after or not POI_URL.fullmatch(ref) for ref in references)
    ):
        raise ValueError("DATAtourisme page is out of order or missing source identifiers")
    leads = {}
    for row in rows:
        if lead := _lead(row, country, region, category):
            leads[lead["source_ref"]] = lead

    positions[current] = None if total <= PAGE_SIZE else references[-1]
    next_sector = next((index % len(SECTORS) for index in range(current + 1, current + 1 + len(SECTORS))
                        if positions[index % len(SECTORS)] is not None), None)
    if next_sector is None:
        return list(leads.values()), "", True
    next_cursor = json.dumps([next_sector, positions], separators=(",", ":"))
    return list(leads.values()), next_cursor, False
