"""Read public organization websites from Peru's official hospitality registry."""

import csv
from io import StringIO
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from overture_source import public_website


API = "https://www.mincetur.gob.pe/Datos_abiertos/DGPDT/"
CATALOG = (
    "https://www.datosabiertos.gob.pe/dataset/"
    "directorio-nacional-de-prestadores-de-servicios-tur%C3%ADsticos-calificados/resource/"
)
LICENCE = "https://opendatacommons.org/licenses/by/1-0/"
ATTRIBUTION = "Ministerio de Comercio Exterior y Turismo (MINCETUR), Directorio Nacional de Prestadores de Servicios Turísticos Calificados"
USER_AGENT = "INKORA Lead Research (+https://inkora-desk.vercel.app/)"
MAX_BYTES = 4_000_000
MAX_ROWS = 20_000
RESOURCES = {
    "": ("Establecimientos_hospedajes_calificados.csv", "fb812e8a", "Hotels", "DISTRITO", "DEPARTAMENTO"),
    "restaurants": ("Restaurantes_calificados.csv", "8fa001ac", "Restaurants", "DES_DIST", "DES_DEPA"),
}


def _lead(row, resource, industry, city_field, region_field):
    name = (row.get("NOMBRE_COMERCIAL") or "").strip()
    city = (row.get(city_field) or "").strip()
    website = (row.get("PAGINA_WEB") or "").strip()
    if not name or name.casefold() in {"-", "no indica", "sin nombre", "sin nombre comercial"} or not city or not website:
        return None
    if "://" not in website:
        website = "https://" + website
    website = public_website([website])
    if not website or len(website) > 300:
        return None
    return {
        "business_name": name[:160],
        "country": "PE",
        "city": city[:80],
        "region": (row.get(region_field) or "").strip()[:80],
        "industry": industry,
        "website": website,
        "source_ref": CATALOG + resource,
        "signals": {"source_license": LICENCE, "source_attribution": ATTRIBUTION},
    }


def peru_hospitality_leads(cursor):
    """Read one ministry snapshot per run, then advance between the two files."""
    if not isinstance(cursor, str) or cursor not in RESOURCES:
        raise ValueError("Invalid MINCETUR hospitality cursor")
    filename, resource, industry, city_field, region_field = RESOURCES[cursor]
    request = Request(API + filename, headers={"Accept": "text/csv", "User-Agent": USER_AGENT})
    with urlopen(request, timeout=20) as response:
        if urlsplit(response.geturl()).hostname not in {"www.mincetur.gob.pe", "mincetur.gob.pe"}:
            raise ValueError("Unexpected MINCETUR download host")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("MINCETUR hospitality file exceeded the byte limit")
    try:
        source = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        source = raw.decode("cp1252")

    # Some official rows contain literal quotes in text fields.
    reader = csv.DictReader(StringIO(source, newline=""), delimiter=";")
    required = {"NOMBRE_COMERCIAL", "PAGINA_WEB", city_field, region_field}
    columns = reader.fieldnames or []
    if len(columns) != len(set(columns)) or not required <= set(columns):
        raise ValueError("Invalid MINCETUR hospitality CSV columns")
    leads = []
    valid_rows = 0
    for count, row in enumerate(reader, start=1):
        if count > MAX_ROWS:
            raise ValueError("MINCETUR hospitality file exceeded the row limit")
        if None in row or any(row.get(field) is None for field in required):
            continue
        valid_rows += 1
        lead = _lead(row, resource, industry, city_field, region_field)
        if lead is not None:
            leads.append(lead)
    if not valid_rows:
        raise ValueError("MINCETUR hospitality file has no readable rows")
    return (leads, "restaurants", False) if not cursor else (leads, "", True)
