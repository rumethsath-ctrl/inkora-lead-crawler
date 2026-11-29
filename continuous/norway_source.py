"""Discover Norwegian businesses with websites from the Brønnøysund registers."""

import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from overture_source import public_website


API = "https://data.brreg.no/enhetsregisteret/api/enheter"
LICENSE = "https://data.norge.no/nlod/no/"
ATTRIBUTION = "Brønnøysundregistrene, Enhetsregisteret. Selected fields normalized by INKORA."
SECTORS = (
    ("86.23", "Dental Clinics"), ("86.21", "Medical Clinics"), ("86.22", "Medical Clinics"),
    ("55.10", "Hotels"), ("69.10", "Law Firms"), ("43.22", "HVAC & Plumbing"),
    ("68.31", "Real Estate"), ("96.21", "Beauty Salons"), ("96.22", "Beauty Salons"),
)
PAGE_SIZE = 100
PAGE_LIMIT = 10_000 // PAGE_SIZE
MAX_RESPONSE = 1_500_000
NUMBER = re.compile(r"[0-9]{9}")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _lead(row, code, industry):
    if (not isinstance(row, dict) or any(row.get(field) for field in (
            "konkurs", "underAvvikling", "underTvangsavviklingEllerTvangsopplosning", "slettedato"))):
        return None
    category = row.get("naeringskode1") or {}
    organization = row.get("organisasjonsform") or {}
    if organization.get("kode") != "AS" or not _text(category.get("kode")).startswith(code):
        return None
    address = row.get("forretningsadresse") or {}
    name = _text(row.get("navn"))
    city = _text(address.get("poststed"))
    org = _text(row.get("organisasjonsnummer"))
    site = _text(row.get("hjemmeside"))
    if not (name and city and NUMBER.fullmatch(org) and site and address.get("landkode") == "NO"):
        return None
    website = public_website([site if "://" in site else "https://" + site])
    if not website or len(website) > 300:
        return None
    return {
        "business_name": name[:160], "country": "NO", "city": city[:80],
        "industry": industry, "website": website,
        "source_ref": f"https://virksomhet.brreg.no/nb/oppslag/enheter/{org}",
        "signals": {"source_license": LICENSE, "source_attribution": ATTRIBUTION},
    }


def norway_leads(cursor):
    """Read one industry page, respecting the register's per-query page limit."""
    if cursor and not re.fullmatch(r"[0-9]:[0-9]{1,2}", cursor):
        raise ValueError("Invalid Norway company registry cursor")
    sector, page = (map(int, cursor.split(":")) if cursor else (0, 0))
    if sector >= len(SECTORS) or page >= PAGE_LIMIT:
        raise ValueError("Norway company registry cursor is out of range")
    code, industry = SECTORS[sector]
    query = {"organisasjonsform": "AS", "naeringskode": code, "size": PAGE_SIZE,
             "page": page, "sort": "organisasjonsnummer,asc"}
    request = Request(API + "?" + urlencode(query), headers={
        "Accept": "application/json", "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with urlopen(request, timeout=20) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Norway company registry response exceeds the size limit")
    payload = json.loads(raw)
    pages = payload.get("page", {})
    rows = payload.get("_embedded", {}).get("enheter", [])
    total_pages = pages.get("totalPages")
    if (pages.get("number") != page or type(total_pages) is not int or total_pages < 0
            or not isinstance(rows, list) or len(rows) > PAGE_SIZE or (not rows and total_pages > page)):
        raise ValueError("Unexpected Norway company registry page")
    leads = [lead for row in rows if (lead := _lead(row, code, industry))]
    if page + 1 < min(total_pages, PAGE_LIMIT):
        return leads, f"{sector}:{page + 1}", False
    done = sector + 1 == len(SECTORS)
    return leads, "" if done else f"{sector + 1}:0", done
