"""Read organization websites from Germany's official 2024 hospital directory."""

from io import BytesIO
from itertools import islice
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from official_world_source import _public_website


CATALOG = "https://www.statistikportal.de/de/veroeffentlichungen/krankenhausverzeichnis"
WORKBOOK = ("https://www.destatis.de/DE/Themen/Gesellschaft-Umwelt/Gesundheit/Krankenhauser/Publikationen/"
            "Downloads-Krankenhaeuser/krankenhausverzeichnis-3500100247005.xlsx?__blob=publicationFile&v=6")
ATTRIBUTION = "Statistische Ämter des Bundes und der Länder, Krankenhausverzeichnis 2024 (31.12.2024)"
PAGE_SIZE = 100
MAX_WORKBOOK = 6_000_000
MAX_ROW_DATA = 28_000_000
SPREADSHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
TABLES = {
    "xl/worksheets/sheet5.xml": ("KH_Name", "Hospitals"),
    "xl/worksheets/sheet6.xml": ("RH_Name", "Rehabilitation clinics"),
}
CELL_COLUMN = re.compile(r"([A-Z]+)[0-9]+")


def _download():
    request = Request(WORKBOOK, headers={"User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)"})
    with urlopen(request, timeout=45) as response:
        payload = response.read(MAX_WORKBOOK + 1)
    if len(payload) > MAX_WORKBOOK:
        raise ValueError("Germany hospital workbook exceeded the download size limit")
    return payload


def _values(row, shared_strings, selected=None):
    values = {}
    for cell in row.iterfind(SPREADSHEET + "c"):
        column = CELL_COLUMN.fullmatch(cell.get("r", ""))
        if not column or (selected is not None and column[1] not in selected):
            continue
        value = cell.findtext(SPREADSHEET + "v", "")
        cell_type = cell.get("t")
        if cell_type == "s" and value:
            value = shared_strings[int(value)]
        if cell_type == "inlineStr":
            value = "".join(node.text or "" for node in cell.iter(SPREADSHEET + "t"))
        values[column[1]] = value.strip()
    return values


def _read_workbook(payload):
    names_seen = set()
    with ZipFile(BytesIO(payload)) as archive:
        required = ["xl/sharedStrings.xml", *TABLES]
        if any(archive.getinfo(member).file_size > MAX_ROW_DATA for member in required):
            raise ValueError("Germany hospital workbook expanded beyond its size limit")
        strings_xml = ET.fromstring(archive.read(required[0]))
        strings = ["".join(node.text or "" for node in item.iter(SPREADSHEET + "t")) for item in strings_xml]
        for path, (name_header, industry) in TABLES.items():
            chosen = None
            with archive.open(path) as worksheet:
                for _, row in ET.iterparse(worksheet, events=("end",)):
                    if row.tag != SPREADSHEET + "row":
                        continue
                    if chosen is None:
                        if row.get("r") == "3":
                            fields = {val: col for col, val in _values(row, strings).items()}
                            chosen = tuple(fields.get(header) for header in (name_header, "Ort", "Internet"))
                            if not all(chosen):
                                raise ValueError("The Germany hospital worksheet headers changed")
                    else:
                        values = _values(row, strings, chosen)
                        name, city, raw_site = (values.get(col, "") for col in chosen)
                        site = _public_website(raw_site)
                        if name and city and site:
                            key = (city.casefold(), urlsplit(site).hostname.removeprefix("www."))
                            if key not in names_seen:
                                names_seen.add(key)
                                yield {"business_name": name[:160], "country": "DE", "city": city[:80],
                                       "industry": industry, "website": site, "source_ref": CATALOG,
                                       "signals": {"source_license": CATALOG, "source_attribution": ATTRIBUTION,
                                                   "qualification_source": "official_hospital_directory"}}
                    row.clear()
            if chosen is None:
                raise ValueError("The Germany hospital worksheet has no header")


def germany_hospital_leads(cursor, fetch=_download):
    """Return one bounded slice of Germany's pinned annual hospital directory."""
    if cursor and (not isinstance(cursor, str) or not re.fullmatch(r"[1-9][0-9]{0,5}", cursor)):
        raise ValueError("Invalid German hospital directory page")
    page = int(cursor or "1")
    start = (page - 1) * PAGE_SIZE
    matches = list(islice(_read_workbook(fetch()), start, start + PAGE_SIZE + 1))
    done = len(matches) <= PAGE_SIZE
    return matches[:PAGE_SIZE], "" if done else str(page + 1), done
