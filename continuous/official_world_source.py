"""Key-free organization lead discovery from published EU TED award notices."""

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

TED_API = "https://api.ted.europa.eu/v3/notices/search"
TED_NOTICE = "https://ted.europa.eu/en/notice/-/detail/"
TED_ATTRIBUTION = (
    "Publications Office of the European Union, Tenders Electronic Daily. "
    "Notice data reused under the European Commission reuse policy: https://ted.europa.eu/en/legal-notice"
)
PAGE_SIZE = 40
MAX_BYTES = 3_500_000
MAX_PAGES = 375
NUMBER = re.compile(r"[1-9][0-9]{0,8}-20[0-9]{2}\Z")
HOST_NAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}\Z")
COUNTRIES = dict(pair.split(":") for pair in (
    "ALB:AL AND:AD ARG:AR ARE:AE AUS:AU AUT:AT BEL:BE BGR:BG BIH:BA BRA:BR CAN:CA CHE:CH CHL:CL CHN:CN "
    "CYP:CY CZE:CZ DEU:DE DNK:DK EGY:EG ESP:ES EST:EE FIN:FI FRA:FR GBR:GB GEO:GE GRC:GR HRV:HR HUN:HU "
    "IDN:ID IND:IN IRL:IE ISL:IS ISR:IL ITA:IT JPN:JP KEN:KE KOR:KR LIE:LI LKA:LK LTU:LT LUX:LU LVA:LV "
    "MCO:MC MDA:MD MEX:MX MKD:MK MLT:MT MNE:ME MAR:MA MYS:MY NLD:NL NOR:NO NZL:NZ PAK:PK PAN:PA PER:PE "
    "PHL:PH POL:PL PRT:PT QAT:QA ROU:RO SAU:SA SGP:SG SRB:RS SVN:SI SVK:SK SWE:SE THA:TH TUN:TN TUR:TR "
    "TWN:TW UKR:UA URY:UY USA:US VNM:VN ZAF:ZA"
).split())
ORG_FORM = re.compile(
    r"(?:\b(?:ltd|limited|llc|llp|inc|corporation|corp|gmbh|ag|ug|kg|mbh|kgaa|bv|nv|"
    r"aps|aktiebolag|oy|oyj|a/s|sarl|sas|sasu|sagl|srl|sro|sprl|sl|slp|"
    r"sp[. ]+z[. ]+o[. ]*o|pty|proprietary|kft|zrt|jsc|cjsc|uche|ab|as|sa|se)\b[., ]*)$",
    re.IGNORECASE,
)
SOLE_TRADER = re.compile(
    r"\b(?:sole trader|natural person|persona fisica|personne physique|fyzick[áa] osoba|"
    r"dzia[łl]alno[śs][ćc] gospodarcz[ąa]|samozaposlen)\b",
    re.IGNORECASE,
)
BLOCKED_DOMAINS = (
    "facebook.com", "fb.com", "instagram.com", "linkedin.com", "lnkd.in", "yelp.com",
    "yelp.ca", "yelp.co.uk", "yelp.com.au", "tiktok.com", "youtube.com", "bit.ly", "goo.gl",
    "linktr.ee", "ted.europa.eu",
)
FIELDS = (
    "publication-number", "publication-date", "winner-name", "winner-country",
    "winner-city", "winner-internet-address", "winner-person", "classification-cpv",
)
INDUSTRIES = (
    (("8513",), "Dental"), (("851", "853"), "Medical and care"),
    (("9832",), "Hairdressing and beauty"), (("98332", "98334"), "Spa and wellness"),
    (("551", "552", "553", "554", "555"), "Hospitality"),
    (("4533", "5072", "5073"), "HVAC and plumbing"),
    (("791",), "Legal"), (("701", "702", "703"), "Real estate"),
)


def _search(body):
    request = Request(TED_API, data=json.dumps(body).encode(), headers={
        "Accept": "application/json", "Content-Type": "application/json",
        "User-Agent": "InkoraLeadResearch/1.0 (+https://inkora-desk.vercel.app)",
    })
    with urlopen(request, timeout=20) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("TED response exceeded the configured size limit")
    return json.loads(data)


def _text_values(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(item.strip() for item in value if isinstance(item, str) and item.strip()))


def _single_winner(value):
    if not isinstance(value, dict):
        names = _text_values(value)
        return names[0] if len(names) == 1 else ""
    languages = {lang: _text_values(names) for lang, names in value.items()}
    # If any language includes multiple winners or identifies another legal name,
    # the API's flattened name and website arrays cannot be joined safely.
    names = {names[0] for names in languages.values() if len(names) == 1}
    if any(len(names) > 1 for names in languages.values()) or len(names) != 1:
        return ""
    return next(iter(names))


def _explicit_company(value):
    flags = value if isinstance(value, list) else [value]
    return bool(flags) and all(flag is False or (isinstance(flag, str) and flag.casefold() in {"false", "no"}) for flag in flags)


def _has_natural_person(value):
    flags = value if isinstance(value, list) else [value]
    return any(flag is True or (isinstance(flag, str) and flag.casefold() in {"true", "yes"}) for flag in flags)


def _public_website(value):
    if len(value) > 350 or re.search(r"[\s\\\x00-\x1f]", value):
        return ""
    try:
        parsed = urlsplit(value if "://" in value else "https://" + value)
        host = (parsed.hostname or "").casefold().rstrip(".").encode("idna").decode("ascii")
        if (parsed.scheme not in {"https", "http"} or parsed.username is not None or parsed.port not in {None, 80, 443}
                or not HOST_NAME.fullmatch(host) or re.search(r"(?:^|\.)google\.[a-z.]+$", host)
                or any(host == site or host.endswith("." + site) for site in BLOCKED_DOMAINS)
                or host.endswith((".internal", ".invalid", ".local", ".localhost", ".onion", ".test"))):
            return ""
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except (ValueError, UnicodeError):
        return ""


def _lead(notice):
    number = notice.get("publication-number")
    if not isinstance(number, str) or not NUMBER.fullmatch(number):
        return None
    name = _single_winner(notice.get("winner-name"))
    countries = _text_values(notice.get("winner-country"))
    cities = _text_values(notice.get("winner-city"))
    sites = _text_values(notice.get("winner-internet-address"))
    person = notice.get("winner-person")
    if (not name or _has_natural_person(person) or SOLE_TRADER.search(name)
            or not (_explicit_company(person) or ORG_FORM.search(name))
            or len(countries) != 1 or len(cities) != 1 or len(sites) != 1):
        return None
    country = COUNTRIES.get(countries[0].upper())
    website = _public_website(sites[0])
    if not country or not website:
        return None
    cpv = _text_values(notice.get("classification-cpv"))
    # CPV describes the awarded work, so this category is a research signal.
    industry = next((label for prefixes, label in INDUSTRIES if any(code.startswith(prefixes) for code in cpv)), "Public procurement supplier")
    return {
        "business_name": name[:160], "website": website, "country": country,
        "city": cities[0][:80], "industry": industry, "source_ref": TED_NOTICE + number,
        "signals": {
            "source_attribution": TED_ATTRIBUTION,
            "qualification_source": "published_procurement_award",
            "ted_publication_number": number,
            "ted_publication_date": notice.get("publication-date"),
        },
    }


def ted_award_winners(cursor, search=_search, today=None):
    """Return one bounded page of organization winners and a seven-day snapshot cursor."""
    today = today or datetime.now(timezone.utc).date()
    if cursor:
        cutoff, separator, page_number = cursor.partition(":")
        if not separator or not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", cutoff) or not re.fullmatch(r"[1-9][0-9]{0,2}", page_number):
            raise ValueError("Invalid TED notice cursor")
        cutoff = datetime.strptime(cutoff, "%Y-%m-%d").date()
        page = int(page_number)
        if cutoff > today or not 1 <= page <= MAX_PAGES:
            raise ValueError("TED notice cursor outside supported range")
        if cutoff < today - timedelta(days=14):
            cutoff, page = today, 1
    else:
        cutoff, page = today, 1
    start = cutoff - timedelta(days=7)
    query = (f"notice-type=can-standard AND winner-internet-address=* "
             f"AND publication-date>={start:%Y%m%d} AND publication-date<{cutoff:%Y%m%d} "
             "SORT BY publication-number DESC")
    result = search({"query": query, "fields": list(FIELDS), "scope": "ALL", "limit": PAGE_SIZE,
                     "page": page, "paginationMode": "PAGE_NUMBER"})
    if not isinstance(result, dict) or result.get("timedOut") is True:
        raise ValueError("TED returned an invalid or timed-out result")
    notifications = result.get("notices")
    count = result.get("totalNoticeCount")
    if (not isinstance(notifications, list) or len(notifications) > PAGE_SIZE
            or type(count) is not int or count < 0 or any(not isinstance(n, dict) for n in notifications)):
        raise ValueError("Unexpected TED notice response")
    leads = [lead for record in notifications if (lead := _lead(record))]
    done = len(notifications) < PAGE_SIZE or page * PAGE_SIZE >= count or page >= MAX_PAGES
    return leads, "" if done else f"{cutoff.isoformat()}:{page + 1}", done
