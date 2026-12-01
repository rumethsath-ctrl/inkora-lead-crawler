"""Collect global business listings into the separate INKORA research queue."""
import argparse
import json
import os
import re
import sys
import time
from itertools import chain
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from additional_regions_source import additional_region_leads
from americas_source import americas_leads
from asia_source import asia_leads
from australia_source import australia_leads
from datatourisme_source import datatourisme_leads
from extended_regions import extended_regions
from finland_company_source import finland_company_leads
from france_rge_source import france_rge_leads
from france_source import france_leads
from germany_source import germany_hospital_leads
from germanic_source import germanic_leads
from ireland_tourism_source import ireland_tourism_leads
from netherlands_education_source import netherlands_education_leads
from new_zealand_source import new_zealand_leads
from norway_source import norway_leads
from ny_health_source import ny_health_leads
from overture_source import ADDITIONAL_INDUSTRY_CATEGORIES, Area, OverturePlacesSource, OvertureQueryError
from peru_hospitality_source import peru_hospitality_leads
from portugal_rnet_source import portugal_rnet_leads
from ror_source import ror_leads
from singapore_childcare_source import singapore_childcare_leads
from south_tyrol_food_source import south_tyrol_food_leads
from taiwan_food_source import taiwan_food_leads
from uk_food_source import uk_food_leads
from wikidata_source import wikidata_leads
from world_regions import world_regions
from official_world_source import ted_award_winners

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oss_crawler import ALLOWED, RejectLeadRedirects

PRIORITY = ("LK", "IN", "SG", "DE", "ZA", "JP", "FR", "NL", "NZ", "BR")
RESTAURANT_SOURCE = "restaurant-overture"
LEAD_FIELDS = ("business_name", "country", "city", "region", "industry", "website", "phone", "source_ref", "signals",
               "source_record_id", "address", "postcode", "contact_status")
RETAINED_FOOD_SOURCE = "uk-fsa-food-businesses"
REGISTRIES = (
    ("ted", "ted-procurement", "TED awards", ted_award_winners, 1),
    ("acnc", "australia-acnc", "Australia ACNC", australia_leads, 7),
    ("taiwan", "taiwan-tourism", "Taiwan Tourism", asia_leads, 14),
    ("south_tyrol", "south-tyrol-lts", "Italy South Tyrol", germanic_leads, 14),
    ("nz_charities", "new-zealand-charities", "New Zealand Charities", new_zealand_leads, 7),
    ("de_hospitals", "germany-hospital-directory", "Germany Hospital Directory", germany_hospital_leads, 90),
    ("mx_denue", "mexico-inegi-denue", "Mexico DENUE", americas_leads, 60),
    ("wikidata", "wikidata-business-websites", "Wikidata", wikidata_leads, 14),
    ("ror", "ror-research-organizations", "Research Organization Registry", ror_leads, 30),
    ("france_education", "fr-education-directory", "France Education Directory", france_leads, 14),
    ("norway_business", "no-brreg-companies", "Norway Brønnøysund Register", norway_leads, 14),
    ("valencia_tourism", "valencia-tourism", "Spain Valencia Tourism", additional_region_leads, 30),
    ("singapore_childcare", "sg-ecda-centres", "Singapore ECDA Centres", singapore_childcare_leads, 7),
    ("finland_prh", "fi-prh-companies", "Finland PRH Trade Register", finland_company_leads, 14),
    ("france_datatourisme", "fr-datatourisme", "France DATAtourisme", datatourisme_leads, 14),
    ("netherlands_education", "nl-duo-schools", "Netherlands DUO School Directory", netherlands_education_leads, 30),
    ("peru_hospitality", "pe-mincetur-hospitality", "Peru MINCETUR Hospitality", peru_hospitality_leads, 30),
    ("ireland_tourism", "ie-failte-ireland", "Ireland Fáilte Tourism", ireland_tourism_leads, 14),
    ("taiwan_restaurants", "taiwan-tourism-restaurants", "Taiwan Tourism Restaurants", taiwan_food_leads, 7),
    ("south_tyrol_restaurants", "south-tyrol-restaurants", "South Tyrol Restaurants", south_tyrol_food_leads, 7),
    ("uk_fsa_restaurants", RETAINED_FOOD_SOURCE, "UK FSA Restaurants and Takeaways", uk_food_leads, 7),
    ("france_rge", "fr-ademe-rge", "France ADEME RGE HVAC register", france_rge_leads, 7),
    ("ny_health", "us-ny-health-hfis", "New York State Health Facilities Information System", ny_health_leads, 14),
    ("portugal_rnet", "pt-turismo-rnet", "Turismo de Portugal lodging register", portugal_rnet_leads, 14),
)


def areas():
    available = [Area(*region) for region in world_regions(exclude=ALLOWED)]
    first = {code: next((area for area in available if area.country == code), None) for code in PRIORITY}
    prioritized = [area for area in first.values() if area is not None]
    return tuple(prioritized + [area for area in available if area not in prioritized])


def restaurant_areas():
    """Keep every distinct baseline and extended footprint, including intake markets."""
    unique = {}
    for region in chain(world_regions(), extended_regions()):
        area = Area(*region)
        unique.setdefault((area.country, area.bbox), area)
    return tuple(unique.values())


def resume(path):
    if not path.exists():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("Invalid research progress file")
    return state


def checkpoint(state, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
    temporary.replace(path)


def retained_food_listing(source, row):
    """Only the explicitly supported official register may omit its website."""
    identifier = row.get("source_record_id")
    return (source == RETAINED_FOOD_SOURCE and row.get("country") == "GB"
            and row.get("website") in (None, "") and row.get("contact_status") == "website_needed"
            and row.get("industry") == "Restaurants & Cafés" and isinstance(identifier, str)
            and re.fullmatch(r"[1-9][0-9]{0,11}", identifier) is not None
            and row.get("source_ref") == "https://api.ratings.food.gov.uk/Establishments/" + identifier)


def publish(app, secret, source, rows):
    rows = [{key: row[key] for key in LEAD_FIELDS if row.get(key)} for row in rows
            if row.get("website") or retained_food_listing(source, row)]
    counts = {"received": 0, "saved": 0, "inserted": 0, "updated": 0}
    opener = build_opener(RejectLeadRedirects())
    for start in range(0, len(rows), 250):
        part = rows[start:start + 250]
        body = json.dumps({"source": source, "leads": part}, ensure_ascii=False).encode("utf-8")
        req = Request(app + "/api/agency/research-leads", data=body, method="POST",
                      headers={"Content-Type": "application/json", "X-Inkora-Secret": secret})
        with opener.open(req, timeout=40) as res:
            result = json.load(res)
        if not isinstance(result, dict) or result.get("ok") is not True or result.get("received") != len(part):
            raise RuntimeError("INKORA research intake did not acknowledge the batch")
        saved = result.get("saved")
        inserted = result.get("inserted")
        updated = result.get("updated")
        if type(saved) is not int or not 0 <= saved <= len(part):
            raise RuntimeError("INKORA research intake returned an invalid saved count")
      