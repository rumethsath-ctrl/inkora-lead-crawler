"""Read published establishment websites from Mexico's INEGI DENUE."""

import codecs
import csv
import io
import re
import time
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile


RELEASE = "2026-05"
DOWNLOAD_ROOT = "https://www.inegi.org.mx/contenidos/masiva/denue/2026_05/"
SOURCE_ROOT = "https://www.inegi.org.mx/app/mapa/denue/default.aspx?id="
ATTRIBUTION = "Fuente: INEGI, Directorio Estadístico Nacional de Unidades Económicas (DENUE), edición 05/2026."
LICENSE = "https://www.inegi.org.mx/inegi/terminos.html"
ARCHIVE_HOSTS = {"www.inegi.org.mx", "inegi.org.mx", "www3.inegi.org.mx"}
MAX_ARCHIVE_BYTES = 160_000_000
MAX_CSV_BYTES = 700_000_000
PAGE_SIZE = 120
STATES = (1, 9, 14, 19, 23, 15, 2, 31, 21, 11, 22, 30, 5, 8, 25, 26, 16, 12, 7,
          24, 27, 20, 13, 18, 28, 10, 32, 29, 4, 3, 17, 6)
INDUSTRIES = {
    "621211": "Dental Clinics", "621111": "Medical Clinics", "621113": "Medical Clinics",
    "621331": "Medical Clinics", "621391": "Medical Clinics", "622111": "Hospitals",
    "531210": "Real Estate", "541110": "Law Firms", "721111": "Hotels", "721112": "Hotels",
    "721113": "Hotels", "238221": "HVAC & Plumbing", "238222": "HVAC & Plumbing",
    "812110": "Beauty Salons",
}
EXCLUDED_HOSTS = {"facebook.com", "fb.com", "instagram.com", "linkedin.com", "tiktok.com", "youtube.com",
                  "tripadvisor.com", "tripadvisor.com.mx", "yelp.com", "goo.gl", "linktr.ee", "bit.ly",
                  "wa.me", "whatsapp.com", "inegi.org.mx", "booking.com", "airbnb.com", "wixsite.com"}
HOST_NAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}\Z")
ROW_ID = re.compile(r"[1-9][0-9]{0,11}\Z")
REQUIRED_COLUMNS = {"id", "nom_estab", "codigo_act", "entidad", "municipio", "localidad", "www", "cve_ent"}


class _OfficialRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if (target.scheme != "https" or target.hostname not in ARCHIVE_HOSTS
                or target.username or target.password or target.port not in (None, 443)):
            raise ValueError("DENUE returned an unexpected download redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(state):
    url = DOWNLOAD_ROOT + f"denue_{state:02}_0526_csv.zip"
    request = Request(url, headers={"User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)"})
    archive = io.BytesIO()
    deadline = time.monotonic() + 90
    with build_opener(_OfficialRedirects()).open(request, timeout=25) as response:
        content_length = response.headers.get("Content-Length", "")
        if content_length.isdigit() and int(content_length) > MAX_ARCHIVE_BYTES:
            raise ValueError("DENUE archive exceeds the supported size")
        while chunk := response.read(256 * 1024):
            if time.monotonic() > deadline:
                raise TimeoutError("DENUE archive download timed out")
            if archive.tell() + len(chunk) > MAX_ARCHIVE_BYTES:
                raise ValueError("DENUE archive exceeds the supported size")
            archive.write(chunk)
    archive.seek(0)
    return archive


def _website(value):
    value = value.strip()
    if not value or len(value) > 300 or re.search(r"[\x00-\x20\x7f\\]", value):
        return ""
    try:
        parsed = urlsplit(value if "://" in value else "https://" + value)
        host = (parsed.hostname or "").casefold().rstrip(".").encode("idna").decode("ascii")
        if (parsed.scheme not in {"http", "https"} or parsed.username is not None
                or parsed.password is not None or parsed.port is not None or not HOST_NAME.fullmatch(host)
                or host.endswith((".internal", ".invalid", ".local", ".localhost", ".test", ".onion"))
                or re.search(r"(?:^|\.)google\.[a-z.]+$", host)
                or any(host == domain or host.endswith("." + domain) for domain in EXCLUDED_HOSTS)):
            return ""
        normalized = urlunsplit((parsed.scheme, host, parsed.path, "", ""))
        return normalized if len(normalized) <= 300 else ""
    except (ValueError, UnicodeError):
        return ""


def _lead(row, state):
    industry = INDUSTRIES.get((row.get("codigo_act") or "").strip())
    identity = (row.get("id") or "").strip()
    name = (row.get("nom_estab") or "").strip()
    city = (row.get("localidad") or "").strip() or (row.get("municipio") or "").strip()
    if (not industry or not ROW_ID.fullmatch(identity) or not city or not name
            or name.casefold() == "sin nombre" or (row.get("cve_ent") or "").strip() not in {str(state), f"{state:02}"}):
        return None
    website = _website(row.get("www") or "")
    if not website:
        return None
    return {
        "business_name": name[:160], "country": "MX", "city": city[:80],
        "region": (row.get("entidad") or "").strip()[:80], "industry": industry,
        "website": website, "source_ref": SOURCE_ROOT + identity,
        "signals": {"source_attribution": ATTRIBUTION, "source_license": LICENSE,
                    "qualification_source": "official_denue_establishment"},
    }


def _page(archive, state, offset):
    qualified = []
    keys = set()
    with ZipFile(archive) as bundle:
        expected = f"denue_inegi_{state:02}_.csv"
        members = [item for item in bundle.infolist() if item.filename.lower().endswith("/" + expected)
                   and "/conjunto_de_datos/" in "/" + item.filename.lower()]
        if len(members) != 1 or members[0].file_size > MAX_CSV_BYTES:
            raise ValueError("Unexpected DENUE archive structure")
        with bundle.open(members[0]) as sample:
            head = sample.read(64 * 1024)
        try:
            codecs.getincrementaldecoder("utf-8-sig")().decode(head, final=False)
            encoding = "utf-8-sig"
        except UnicodeDecodeError:
            encoding = "cp1252"
        with bundle.open(members[0]) as csv_file, io.TextIOWrapper(csv_file, encoding=encoding, errors="replace", newline="") as handle:
            reader = csv.DictReader(handle)
            if not REQUIRED_COLUMNS.issubset(reader.fieldnames or []):
                raise ValueError("DENUE CSV is missing required columns")
            for index, row in enumerate(reader):
                if index < offset or not (lead := _lead(row, state)):
                    continue
                host = urlsplit(lead["website"]).hostname.removeprefix("www.")
                key = (lead["city"].casefold(), host)
                if key in keys:
                    continue
                if len(qualified) == PAGE_SIZE:
                    return qualified, index
                keys.add(key)
                qualified.append(lead)
    return qualified, None


def americas_leads(cursor, download=_download):
    """Return one verified page and a cursor carrying only the release and position."""
    state_index = offset = 0
    if cursor:
        match = re.fullmatch(r"(20[0-9]{2}-[0-9]{2}):([0-9]{1,2}):([0-9]{1,7})", cursor)
        if not match:
            raise ValueError("Invalid DENUE cursor")
        if match[1] == RELEASE:
            state_index, offset = int(match[2]), int(match[3])
            if state_index >= len(STATES):
                raise ValueError("DENUE state is outside the supported range")
    leads, next_offset = _page(download(STATES[state_index]), STATES[state_index], offset)
    if next_offset is not None:
        return leads, f"{RELEASE}:{state_index}:{next_offset}", False
    state_index += 1
    done = state_index >= len(STATES)
    return leads, "" if done else f"{RELEASE}:{state_index}:0", done
