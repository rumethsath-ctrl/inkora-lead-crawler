"""Build a reviewable catalogue from GitHub's public repository search metadata."""

import argparse
from collections import Counter
import csv
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


API = "https://api.github.com/search/repositories"
SEARCH_SCOPE = "is:public archived:false"
QUERY_THEMES = {
    "lead_generation": '"lead generation" in:name,description,topics',
    "lead_generation_readme": '"lead generation" in:readme',
    "business_directory": '"business directory" in:name,description,topics',
    "company_registry": '"company registry" in:name,description,topics',
    "business_data": '"business data" in:name,description,topics',
    "geographic_discovery": '"points of interest" in:name,description,topics',
    "open_business_data": '"open data" business in:name,description,topics',
    "public_procurement": '"public procurement" in:name,description,topics',
    "establishment_register": '"business register" in:name,description,topics',
}
ELIGIBLE_LICENSES = {
    "0BSD", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "CC0-1.0", "ISC", "MIT", "MIT-0",
    "Unlicense", "Zlib",
}
EXCLUSIONS = re.compile(
    r"\b(?:linkedin|sales[\W_]+navigator|google[\W_]+maps|g[\W_]*maps|google[\W_]+places|"
    r"g[\W_]*places|facebook|instagram|yelp|tiktok|whatsapp|apollo\.io|zoominfo|"
    r"captcha|proxy[\W_]+rotat\w*|spam|mass[\W_]+mail|bulk[\W_]+mail|stealth[\W_]+scrap\w*)\b",
    re.IGNORECASE,
)
REPO_NAME = re.compile(r"[a-zA-Z0-9-]{1,39}/[a-zA-Z0-9_.-]{1,100}\Z")
CURATED = {
    "ad-freiburg/qlever": {"role": "live public API backend", "provider": "Wikimedia Wikidata"},
    "ror-community/ror-api": {"role": "live public API", "provider": "Research Organization Registry"},
    "duckdb/duckdb": {"role": "active query engine", "provider": "Overture Maps Places"},
    "ckan/ckan": {"role": "live public API", "provider": "Australia ACNC"},
    "noi-techpark/opendatahub-content-api": {"role": "live public API", "provider": "Italy South Tyrol"},
    "gov-tw/tbroc_gov_tw": {"role": "dataset reference", "provider": "Taiwan Tourism"},
    "olitreadwell/awesome-nz-open-data": {"role": "dataset reference", "provider": "New Zealand Charities Services"},
    "odata/odata.net": {"role": "protocol reference", "provider": "New Zealand Charities Services"},
    "centrofuturociudades/mxcensus": {"role": "dataset reference", "provider": "Mexico INEGI DENUE"},
}
CATALOG_CATEGORY = {
    "lead_generation": "API and workflow integration",
    "business_directory": "Business directories and company registries",
    "company_registry": "Business directories and company registries",
    "business_data": "Company and contact enrichment",
    "geographic_discovery": "Maps and geographic business discovery",
    "open_business_data": "Government and open business datasets",
    "public_procurement": "Government and open business datasets",
    "establishment_register": "Business directories and company registries",
}
TOOL_SIGNAL = re.compile(
    r"\b(?:api|mcp|sdk|cli|dataset|databases?|data feed|data source|scrap\w*|crawler|search|"
    r"lookup|verif\w*|validat\w*|download\w*|extract\w*|collect\w*|index\w*|import\w*)\b", re.IGNORECASE,
)
LEAD_RESEARCH = re.compile(
    r"\b(?:lead[s]? (?:discover\w*|find\w*|enrich\w*|research|search)|"
    r"find\w* (?:new |qualified |b2b )?leads|company (?:lookup|enrichment)|business prospect\w*)\b",
    re.IGNORECASE,
)
REGISTRY = re.compile(r"\b(?:company registr\w*|business register|business director\w*|corporate registr\w*)\b", re.IGNORECASE)
PROCUREMENT = re.compile(r"\b(?:public procurement|contracts? award\w*|government tenders?|open contracting)\b", re.IGNORECASE)
MAP_DATA = re.compile(r"\b(?:openstreetmap|geofabrik|overpass|overture maps|osm|geojson|map data)\b", re.IGNORECASE)
PERSONAL_CONTACTS = re.compile(r"\b(?:personal email|emails? of people|find anyone.?s email|dm automation|automate.{0,12}dms)\b", re.IGNORECASE)


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("GitHub search returned an unexpected redirect")


def search(query, page, per_page, token):
    params = {"q": query, "page": page, "per_page": per_page}
    url = API + "?" + urlencode(params)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "INKORA-RepositoryInventory/1.0",
               "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers)
    opener = build_opener(RejectRedirects())
    for attempt in range(3):
        try:
            with opener.open(request, timeout=18) as response:
                raw = response.read(4_000_001)
                if len(raw) > 4_000_000:
                    raise ValueError("GitHub search response was too large")
                return json.loads(raw)
        except HTTPError as error:
            if error.code not in (403, 429, 502, 503, 504) or attempt == 2:
                raise
            retry_after = error.headers.get("Retry-After", "")
            reset = error.headers.get("X-RateLimit-Reset", "")
            if retry_after.isdigit():
                wait = int(retry_after)
            elif error.headers.get("X-RateLimit-Remaining") == "0" and reset.isdigit():
                wait = max(1, int(reset) - time.time() + 1)
            elif error.code in (403, 429):
                raise
            else:
                wait = 2 ** attempt
            if wait > 60:
                raise
            time.sleep(wait)


def repo_key(value):
    if not isinstance(value, str):
        return ""
    if "://" in value:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.netloc.casefold() != "github.com":
            return ""
        value = parsed.path.strip("/")
    return value.casefold() if REPO_NAME.fullmatch(value) else ""


def existing_index(path):
    if path is None:
        return set()
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    return {key for part in value["parts"] for _, url in part if (key := repo_key(url))}


def inventory_item(item):
    name = item.get("full_name")
    key = repo_key(name)
    identity = item.get("id")
    if not key or not isinstance(identity, int) or item.get("private") is not False:
        return None
    description = str(item.get("description") or "")[:400]
    topics = [str(x)[:48] for x in item.get("topics") or [] if isinstance(x, str)][:20]
    licence = (item.get("license") or {}).get("spdx_id") or "UNKNOWN"
    if key in CURATED:
        status = "curated"
    elif item.get("fork") or item.get("archived") or item.get("mirror_url"):
        status = "fork_archive_or_mirror"
    elif EXCLUSIONS.search(" ".join([key, description, *topics]).replace("_", "-")):
        status = "excluded_platform_or_purpose"
    elif licence not in ELIGIBLE_LICENSES:
        status = "licence_review"
    else:
        status = "review_candidate"
    return {"id": identity, "repository": name, "url": "https://github.com/" + quote(name, safe="/"),
            "licence": licence, "description": description, "stars": item.get("stargazers_count", 0),
            "updated_at": item.get("pushed_at"), "status": status, "themes": [], "key": key}


def build(themes, page_limit, per_page, request, known, date_scope=None):
    repositories = {}
    search_counts = {}
    errors = []
    raw_rows = 0
    for theme, phrase in themes.items():
        query = f"{phrase} {SEARCH_SCOPE}" + (f" created:{date_scope}" if date_scope else "")
        record = {"query": query, "matched": None, "indexed": 0, "incomplete": False, "limited": False}
        search_counts[theme] = record
        for page in range(1, page_limit + 1):
            try:
                payload = request(query, page, per_page)
                items = payload["items"]
                total = payload["total_count"]
                if not isinstance(items, list) or not isinstance(total, int):
                    raise ValueError("Unexpected GitHub search response")
            except (KeyError, ValueError, OSError) as error:
                reason = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
                errors.append({"theme": theme, "page": page, "reason": reason})
                break
            if page == 1:
                record["matched"] = total
            record["incomplete"] |= bool(payload.get("incomplete_results"))
            for item in items:
                if row := inventory_item(item):
                    raw_rows += 1
                    record["indexed"] += 1
                    stored = repositories.setdefault(row["id"], row)
                    if theme not in stored["themes"]:
                        stored["themes"].append(theme)
            if len(items) < per_page or page * per_page >= min(total, 1000):
                break
        record["limited"] = record["matched"] is not None and record["indexed"] < record["matched"]
    ordered = sorted(repositories.values(), key=lambda row: (row["status"], -row["stars"], row["key"]))
    for row in ordered:
        row["in_existing_inventory"] = row.pop("key") in known
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "searches": search_counts,
        "summary": {
            "retrieved_matches": raw_rows, "unique_repositories": len(ordered),
            "duplicate_occurrences": raw_rows - len(ordered),
            "matched_existing_inventory": sum(row["in_existing_inventory"] for row in ordered),
            "by_status": dict(Counter(row["status"] for row in ordered)),
            "by_licence": dict(Counter(row["licence"] for row in ordered)),
        },
        "curated_projects": {f"https://github.com/{key}": item for key, item in CURATED.items()},
        "search_errors": errors,
        "repositories": ordered,
    }


def created_range(value):
    try:
        start, end = (date.fromisoformat(item) for item in value.split(".."))
        if start > end:
            raise ValueError
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use YYYY-MM-DD..YYYY-MM-DD in ascending order") from error
    return f"{start}..{end}"


def load_optional(path, reader):
    return reader(path) if path is not None else []


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def legacy_repos(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return [key for row in csv.DictReader(stream) if (key := repo_key(row.get("github_url")))]


def catalog_category(candidate):
    text = f"{candidate['repository']} {candidate['description']}".replace("-", " ").replace("_", " ")
    themes = set(candidate["themes"])
    if PERSONAL_CONTACTS.search(text):
        return ""
    if LEAD_RESEARCH.search(text) and themes.intersection({"lead_generation", "business_data", "lead_generation_readme"}):
        return "Company and contact enrichment"
    if not TOOL_SIGNAL.search(text):
        return ""
    for theme in ("company_registry", "establishment_register", "business_directory"):
        if theme in themes and REGISTRY.search(text):
            return CATALOG_CATEGORY[theme]
    if "public_procurement" in themes and PROCUREMENT.search(text):
        return CATALOG_CATEGORY["public_procurement"]
    if "geographic_discovery" in themes and MAP_DATA.search(text):
        return CATALOG_CATEGORY["geographic_discovery"]
    if "open_business_data" in themes and REGISTRY.search(text):
        return CATALOG_CATEGORY["open_business_data"]
    return ""


def append_candidates(report, prior, known):
    """Map directly relevant licensed metadata into INKORA's unreviewed registry seed."""
    if not prior or not re.fullmatch(r"NL-[0-9]{5,}", prior[-1].get("id", "")):
        raise ValueError("The previous INKORA catalog part and its end ID are required")
    start = int(prior[-1]["id"].removeprefix("NL-"))
    rows = list(prior)
    used = known | {key for row in prior if (key := repo_key(row.get("url")))}
    for candidate in report["repositories"]:
        if candidate["status"] != "review_candidate" or candidate["licence"] not in ELIGIBLE_LICENSES:
            continue
        key = repo_key(candidate["url"])
        if not key or key in used:
            continue
        category = catalog_category(candidate)
        if not category:
            continue  # An incidental README match is too weak for the Desk registry.
        count = len(rows) - len(prior) + 1
        rows.append({"id": f"NL-{start + count:05d}", "name": candidate["repository"],
                     "url": "https://github.com/" + key, "homepage": "", "category": category,
                     "licence": candidate["licence"], "method": "github_tool",
                     "description": candidate["description"], "stars": candidate["stars"]})
        used.add(key)
    return rows


def write_json(path, value, pretty=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2 if pretty else None) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--theme", action="append", choices=QUERY_THEMES)
    parser.add_argument("--pages", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--per-page", type=int, choices=range(1, 101), default=100, metavar="1–100")
    parser.add_argument("--created", type=created_range)
    parser.add_argument("--existing-index", type=Path, help="Compare against INKORA's existing catalog index")
    parser.add_argument("--legacy-registry", type=Path)
    parser.add_argument("--append-to", type=Path, help="Existing INKORA seed JSON part")
    parser.add_argument("--seed-output", type=Path, help="Write an extended copy of the existing seed part")
    parser.add_argument("--from-report", type=Path, help="Use a saved inventory instead of requesting GitHub again")
    args = parser.parse_args()
    if bool(args.append_to) != bool(args.seed_output):
        parser.error("--append-to and --seed-output must be supplied together")
    themes = {key: QUERY_THEMES[key] for key in (args.theme or QUERY_THEMES)}
    token = os.environ.get("GITHUB_TOKEN", "").strip()

    def request(query, page, per_page):
        return search(query, page, per_page, token)

    known = existing_index(args.existing_index) | set(load_optional(args.legacy_registry, legacy_repos))
    prior = load_optional(args.append_to, read_json)
    known.update(key for row in prior if (key := repo_key(row.get("url"))))
    if args.from_report:
        report = read_json(args.from_report)
        for row in report["repositories"]:
            row["in_existing_inventory"] = repo_key(row["url"]) in known
        report["summary"]["matched_existing_inventory"] = sum(row["in_existing_inventory"] for row in report["repositories"])
    else:
        # GitHub returns at most 1,000 repositories per search, including filtered searches.
        pages = min(args.pages, 1000 // args.per_page)
        report = build(themes, pages, args.per_page, request, known, args.created)
    if args.seed_output:
        extended = append_candidates(report, prior, known)
        write_json(args.seed_output, extended)
        report["summary"]["new_seed_entries"] = len(extended) - len(prior)
    write_json(args.output, report, pretty=True)
    print(json.dumps({"summary": report["summary"], "searches": report["searches"],
                      "search_errors": report["search_errors"]}, ensure_ascii=False))
    return int(bool(report["search_errors"]))


if __name__ == "__main__":
    sys.exit(main())
