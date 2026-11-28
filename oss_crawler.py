"""Inkorareceptionist lead finder.

Finds local businesses in US, GB, AU, CA and AE from OpenStreetMap (free public data, no paid API),
reads each business website for a public contact email, scores the lead and sends it to the app:
    POST <VERCEL_APP_URL>/api/agency/leads      header X-Inkora-Secret: <WEBHOOK_SECRET>
It searches city by city (small, fast map queries) and rotates through the cities, so repeated runs
cover new places. Every run also writes leads_<date>.csv, which opens in Excel.

Examples
    python oss_crawler.py --country AE --industry dental --limit 20
    python oss_crawler.py --country ALL --industry auto --cities 3 --limit 25
Environment: WEBHOOK_SECRET (required unless --dry-run), VERCEL_APP_URL (optional).
Only the Python standard library is used.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import socket
import sys
import time
from datetime import date, datetime, timezone
from urllib.parse import quote, urljoin, urlparse
from urllib.request import Request, urlopen
from concurrent.futures import ThreadPoolExecutor

ALLOWED = ("US", "GB", "AU", "CA", "AE")
APP_DEFAULT = "https://inkora-receptionist.vercel.app"
UA = "InkoraReceptionist-LeadFinder/2.0 (https://inkora-receptionist.vercel.app)"
BROWSER_UA = "Mozilla/5.0 (compatible; InkoraReceptionist-LeadFinder/2.0; +https://inkora-receptionist.vercel.app)"
# overpass-api.de now answers heavy clients with 406 and bans those that retry (OSM community, June 2026), so it is not
# used; the other public instances get small queries (one tag at a time, a few hundred results) that finish in time.
OVERPASS = (
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

# what to look for on the map, per kind of business
INDUSTRIES = {
    "dental": ['["amenity"="dentist"]', '["healthcare"="dentist"]'],
    "salon": ['["shop"="hairdresser"]', '["shop"="beauty"]'],
    "veterinary": ['["amenity"="veterinary"]'],
    "law": ['["office"="lawyer"]'],
    "medical": ['["amenity"="clinic"]', '["amenity"="doctors"]'],
    "medspa": ['["healthcare:speciality"~"dermatology|plastic_surgery|cosmetic"]', '["shop"="beauty"]["beauty"~"spa|skin_care|cosmetics"]'],
    "physio": ['["healthcare"="physiotherapist"]'],
    "plumber": ['["craft"="plumber"]'],
    "hvac": ['["craft"="hvac"]', '["craft"="heating_engineer"]'],
    "roofing": ['["craft"="roofer"]'],
    "electrician": ['["craft"="electrician"]'],
    "auto": ['["shop"="car_repair"]'],
    "realestate": ['["office"="estate_agent"]'],
    "accounting": ['["office"="accountant"]'],
    "hotel": ['["tourism"="hotel"]'],
    "spa": ['["leisure"="spa"]', '["shop"="massage"]'],
}

# city: (south, west, north, east, state or region, timezone)
CITIES = {
    "US": {
        "New York": (40.55, -74.10, 40.92, -73.70, "NY", "America/New_York"),
        "Los Angeles": (33.80, -118.55, 34.25, -118.10, "CA", "America/Los_Angeles"),
        "Chicago": (41.70, -87.90, 42.05, -87.52, "IL", "America/Chicago"),
        "Houston": (29.55, -95.65, 29.95, -95.15, "TX", "America/Chicago"),
        "Phoenix": (33.30, -112.25, 33.70, -111.85, "AZ", "America/Phoenix"),
        "Philadelphia": (39.87, -75.28, 40.10, -74.96, "PA", "America/New_York"),
        "San Antonio": (29.30, -98.70, 29.65, -98.30, "TX", "America/Chicago"),
        "San Diego": (32.60, -117.28, 32.95, -116.95, "CA", "America/Los_Angeles"),
        "Dallas": (32.65, -97.00, 33.00, -96.60, "TX", "America/Chicago"),
        "Austin": (30.15, -97.90, 30.45, -97.60, "TX", "America/Chicago"),
        "Miami": (25.70, -80.35, 25.95, -80.12, "FL", "America/New_York"),
        "Atlanta": (33.65, -84.50, 33.90, -84.28, "GA", "America/New_York"),
        "Seattle": (47.50, -122.42, 47.73, -122.24, "WA", "America/Los_Angeles"),
        "Denver": (39.62, -105.10, 39.85, -104.85, "CO", "America/Denver"),
        "Boston": (42.28, -71.17, 42.40, -70.99, "MA", "America/New_York"),
        "Las Vegas": (36.05, -115.32, 36.30, -115.05, "NV", "America/Los_Angeles"),
        "Nashville": (36.05, -86.92, 36.28, -86.65, "TN", "America/Chicago"),
        "Charlotte": (35.10, -80.95, 35.35, -80.70, "NC", "America/New_York"),
        "Tampa": (27.87, -82.55, 28.08, -82.38, "FL", "America/New_York"),
        "Orlando": (28.42, -81.48, 28.62, -81.28, "FL", "America/New_York"),
    },
    "GB": {
        "London": (51.40, -0.30, 51.60, 0.05, "England", "Europe/London"),
        "Manchester": (53.40, -2.32, 53.55, -2.15, "England", "Europe/London"),
        "Birmingham": (52.40, -1.98, 52.55, -1.78, "England", "Europe/London"),
        "Leeds": (53.74, -1.65, 53.86, -1.45, "England", "Europe/London"),
        "Glasgow": (55.80, -4.38, 55.92, -4.15, "Scotland", "Europe/London"),
        "Edinburgh": (55.90, -3.30, 55.99, -3.10, "Scotland", "Europe/London"),
        "Liverpool": (53.35, -3.02, 53.47, -2.85, "England", "Europe/London"),
        "Bristol": (51.41, -2.68, 51.51, -2.52, "England", "Europe/London"),
        "Sheffield": (53.33, -1.55, 53.43, -1.38, "England", "Europe/London"),
        "Newcastle": (54.95, -1.70, 55.02, -1.55, "England", "Europe/London"),
        "Nottingham": (52.91, -1.22, 52.99, -1.10, "England", "Europe/London"),
        "Cardiff": (51.45, -3.25, 51.53, -3.12, "Wales", "Europe/London"),
    },
    "AU": {
        "Sydney": (-33.98, 151.05, -33.78, 151.30, "NSW", "Australia/Sydney"),
        "Melbourne": (-37.90, 144.85, -37.72, 145.08, "VIC", "Australia/Melbourne"),
        "Brisbane": (-27.55, 152.95, -27.38, 153.10, "QLD", "Australia/Brisbane"),
        "Perth": (-32.02, 115.78, -31.88, 115.95, "WA", "Australia/Perth"),
        "Adelaide": (-34.98, 138.52, -34.85, 138.68, "SA", "Australia/Adelaide"),
        "Gold Coast": (-28.10, 153.35, -27.92, 153.46, "QLD", "Australia/Brisbane"),
        "Canberra": (-35.35, 149.05, -35.20, 149.20, "ACT", "Australia/Sydney"),
        "Newcastle": (-32.97, 151.68, -32.88, 151.80, "NSW", "Australia/Sydney"),
    },
    "CA": {
        "Toronto": (43.60, -79.50, 43.78, -79.28, "ON", "America/Toronto"),
        "Vancouver": (49.20, -123.22, 49.32, -123.02, "BC", "America/Vancouver"),
        "Montreal": (45.45, -73.70, 45.58, -73.52, "QC", "America/Toronto"),
        "Calgary": (50.95, -114.20, 51.12, -113.95, "AB", "America/Edmonton"),
        "Ottawa": (45.35, -75.78, 45.46, -75.62, "ON", "America/Toronto"),
        "Edmonton": (53.47, -113.60, 53.60, -113.40, "AB", "America/Edmonton"),
        "Winnipeg": (49.82, -97.25, 49.95, -97.05, "MB", "America/Winnipeg"),
        "Mississauga": (43.52, -79.72, 43.65, -79.55, "ON", "America/Toronto"),
    },
    "AE": {
        "Dubai": (25.05, 55.10, 25.30, 55.42, "Dubai", "Asia/Dubai"),
        "Abu Dhabi": (24.38, 54.30, 24.55, 54.65, "Abu Dhabi", "Asia/Dubai"),
        "Sharjah": (25.28, 55.36, 25.40, 55.48, "Sharjah", "Asia/Dubai"),
        "Ajman": (25.37, 55.42, 25.43, 55.52, "Ajman", "Asia/Dubai"),
        "Al Ain": (24.15, 55.65, 24.28, 55.82, "Abu Dhabi", "Asia/Dubai"),
    },
}

EMAIL_RE = re.compile(r"[A-Z0-9][A-Z0-9._%+-]{0,63}@[A-Z0-9][A-Z0-9.-]{0,190}\.[A-Z]{2,24}", re.I)
BAD_EMAIL = re.compile(r"\.(png|jpe?g|gif|webp|svg|css|js)$|@(sentry|example|domain|email|yourdomain|sentry-next|wixpress)\.|^(noreply|no-reply|donotreply|user|name|email|your|you|test|abuse|postmaster|privacy|dpo|webmaster)@|@\d|u003e", re.I)
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "aol.com", "live.com", "me.com", "msn.com", "yahoo.co.uk", "hotmail.co.uk", "btinternet.com", "bigpond.com"}
CONTACT_LINK = re.compile(r"href=[\"']([^\"'#]{1,200})[\"'][^>]*>[^<]{0,40}(contact|get in touch|about)", re.I)
GOOD_LOCAL = ("info", "hello", "contact", "reception", "office", "enquiries", "inquiries", "admin", "appointments", "bookings", "team", "frontdesk", "mail", "practice", "clinic")


def log(text: str) -> None:
    print(text, flush=True)


def fetch(url: str, timeout: int = 15, limit: int = 600_000) -> str:
    req = Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "en"})
    with urlopen(req, timeout=timeout) as res:
        return res.read(limit).decode("utf-8", "ignore")


_SERVER_FAILS: dict[str, int] = {}


def overpass(query: str) -> dict:
    """Ask a public map server. They refuse clients without a clear User-Agent, Referer and Accept header.
    A server that refused twice in this run (for example overpass-api.de answering 406) is tried last, so the
    16-minute run is spent collecting instead of waiting on a server that keeps saying no."""
    last = "no server answered"
    order = sorted(OVERPASS, key=lambda u: _SERVER_FAILS.get(u, 0) >= 2)
    for url in order:
        host = url.split("/")[2]
        req = Request(url, data=("data=" + quote(query)).encode(), method="POST", headers={
            "User-Agent": UA, "Referer": APP_DEFAULT + "/", "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en", "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urlopen(req, timeout=40) as res:
                data = json.loads(res.read(30_000_000).decode("utf-8", "ignore"))
            log(f"    map server {host}: {len(data.get('elements', []))} places")
            _SERVER_FAILS[url] = 0
            return data
        except Exception as err:  # try the next server
            _SERVER_FAILS[url] = _SERVER_FAILS.get(url, 0) + 1
            last = f"{host}: {str(err)[:120]}"
            log(f"    map server {last}")
            time.sleep(2)
    raise RuntimeError(last)


def discover(country: str, city: str, industry: str, limit: int) -> list[dict]:
    south, west, north, east, region, tz = CITIES[country][city]
    box = f"({south},{west},{north},{east})"
    elements = []
    for tag in INDUSTRIES[industry]:
        # one small query per tag: [timeout:25] and a result cap keep each request light for the public servers
        query = f"[out:json][timeout:25];(nwr{tag}[\"website\"]{box};nwr{tag}[\"contact:website\"]{box};);out tags {max(1, min(limit * 2, 300))};"
        try:
            elements += overpass(query).get("elements", [])
        except Exception as err:
            log(f"    {tag}: {str(err)[:120]}")
        if len(elements) >= limit * 2:
            break
    found, seen = [], set()
    for item in elements:
        tags = item.get("tags", {})
        name = (tags.get("name") or "").strip()
        website = (tags.get("website") or tags.get("contact:website") or "").strip()
        if not name or not website:
            continue
        if not website.startswith(("http://", "https://")):
            website = "https://" + website
        host = (urlparse(website).hostname or "").lower().removeprefix("www.")
        if not host or host in seen or any(s in host for s in ("facebook.com", "instagram.com", "linktr.ee", "google.com", "yelp.")):
            continue
        seen.add(host)
        found.append({
            "business_name": name[:160], "website": website[:300], "domain": host, "industry": industry, "country": country,
            "city": tags.get("addr:city") or city, "region": tags.get("addr:state") or tags.get("addr:province") or region, "timezone": tz,
            "phone": tags.get("phone") or tags.get("contact:phone"),
            "osm_email": (tags.get("email") or tags.get("contact:email") or "").strip().lower() or None,
            "source_ref": f"https://www.openstreetmap.org/{item.get('type', 'node')}/{item.get('id', '')}",
        })
        if len(found) >= limit:
            break
    return found


def pick_email(candidates: list[str], domain: str) -> str | None:
    best, best_rank = None, -1
    for raw in candidates:
        email = raw.strip().strip(".").lower()
        if len(email) > 100 or BAD_EMAIL.search(email) or email.count("@") != 1:
            continue
        local, host = email.split("@")
        rank = 1
        if host == domain or host.endswith("." + domain) or domain.endswith("." + host):
            rank += 4
        elif host in FREE_MAIL:
            rank += 2
        if local in GOOD_LOCAL:
            rank += 2
        if rank > best_rank:
            best, best_rank = email, rank
    return best


def has_mail_server(email: str | None) -> bool:
    if not email:
        return False
    try:
        socket.getaddrinfo(email.rsplit("@", 1)[1], 25)
        return True
    except OSError:
        return False


def enrich(lead: dict, delay: float) -> dict:
    html = ""
    try:
        html = fetch(lead["website"])
    except Exception:
        pass
    emails = EMAIL_RE.findall(html.replace("%40", "@").replace("&#64;", "@").replace(" [at] ", "@"))
    if lead.get("osm_email"):
        emails.insert(0, lead["osm_email"])
    email = pick_email(emails, lead["domain"])
    if not email and html:
        match = CONTACT_LINK.search(html)
        targets = [urljoin(lead["website"], match.group(1))] if match else []
        targets += [urljoin(lead["website"], "/contact"), urljoin(lead["website"], "/contact-us")]
        for url in targets[:2]:
            try:
                page = fetch(url, 12)
            except Exception:
                continue
            email = pick_email(EMAIL_RE.findall(page.replace("%40", "@").replace("&#64;", "@")), lead["domain"])
            html += page
            if email:
                break
    booking = bool(re.search(r"book (now|online|an appointment)|online booking|schedule (an )?appointment|calendly|zocdoc|fresha|booksy", html, re.I))
    chat = bool(re.search(r"intercom|drift\.com|tawk\.to|livechat|zendesk|crisp\.chat|tidio|hubspot", html, re.I))
    hiring = bool(re.search(r"hiring (a )?receptionist|receptionist (wanted|needed|position|vacancy)|front desk (position|vacancy|coordinator wanted)", html, re.I))
    after_hours = bool(re.search(r"after[- ]hours|closed (on )?(saturday|sunday|weekends)|leave (us )?a (message|voicemail)", html, re.I))
    score = 20
    score += 30 if email else 0
    score += 10 if email and has_mail_server(email) else 0
    score += 10 if lead.get("phone") else 0
    score += 10 if not chat else 0
    score += 10 if not booking else 0
    score += 10 if hiring or after_hours else 0
    lead.update({
        "email": email, "email_status": "valid" if email and has_mail_server(email) else None,
        "score": min(100, score if html else 15),
        "signals": {"has_chat_widget": chat, "has_online_booking": booking, "hiring_receptionist": hiring, "mentions_after_hours": after_hours, "website_reachable": bool(html)},
    })
    time.sleep(delay)
    return lead


def send(app: str, secret: str, batch: str, leads: list[dict]) -> dict:
    keep = ("business_name", "website", "email", "email_status", "country", "region", "city", "timezone", "industry", "phone", "score", "signals", "source_ref")
    rows = [{k: lead[k] for k in keep if lead.get(k) not in (None, "")} for lead in leads]
    total = {"received": 0, "inserted": 0, "updated": 0, "outside_markets": 0, "invalid": 0, "suppressed": 0}
    for i in range(0, len(rows), 500):
        body = json.dumps({"source": "oss_crawler", "crawl_batch": batch, "leads": rows[i:i + 500]}).encode()
        req = Request(app.rstrip("/") + "/api/agency/leads", data=body, method="POST", headers={"X-Inkora-Secret": secret, "Content-Type": "application/json", "User-Agent": UA})
        with urlopen(req, timeout=60) as res:
            answer = json.loads(res.read().decode() or "{}")
        for key in total:
            total[key] += int(answer.get(key) or 0)
    return total


def import_csv(path: str, app: str, secret: str, dry_run: bool) -> int:
    """Send an existing lead file (for example the continuous collector's leads.csv) to the app. The app keeps one row
    per email or website and refuses countries outside US, GB, AU, CA and AE, so sending a row twice is harmless."""
    if not os.path.exists(path):
        log(f"STOPPED: {path} not found")
        return 2
    leads = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            country = (row.get("country") or "").strip().upper()
            name = (row.get("business_name") or "").strip()
            if country not in ALLOWED or not name:
                continue
            website = (row.get("website") or "").strip()
            if website and not website.startswith(("http://", "https://")):
                website = "https://" + website
            email = (row.get("email") or "").strip().lower() or None
            if not website and not email:
                continue
            refs = (row.get("source_refs") or "").split()
            leads.append({k: v for k, v in {
                "business_name": name[:160], "website": website[:300] or None, "email": email,
                "phone": (row.get("phone") or "").strip() or None, "country": country,
                "city": (row.get("city") or "").strip().title()[:80] or None, "industry": (row.get("industry") or "").strip()[:60] or None,
                "source_ref": refs[0][:300] if refs else None, "score": 40 if email else 20,
            }.items() if v not in (None, "")})
    log(f"{len(leads)} businesses with a website or email in allowed countries")
    if dry_run or not leads:
        return 0
    total = send(app, secret, "import-" + datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M"), leads)
    log("sent to the app: " + json.dumps(total))
    return 0


def rotate(names: list[str], count: int, offset: int) -> list[str]:
    if count >= len(names):
        return names
    start = (offset * count) % len(names)
    return [names[(start + i) % len(names)] for i in range(count)]


def main() -> int:
    ap = argparse.ArgumentParser(description="Find local business leads from OpenStreetMap and send them to the Inkorareceptionist app.")
    ap.add_argument("--country", default="ALL", help="US, GB, AU, CA, AE or ALL")
    ap.add_argument("--industry", default="auto", help="one of: " + ", ".join(INDUSTRIES) + ", or auto (rotates)")
    ap.add_argument("--city", default="", help="one city name (default: rotate through the built-in list)")
    ap.add_argument("--cities", type=int, default=2, help="how many cities per country in this run")
    ap.add_argument("--limit", type=int, default=25, help="businesses per city")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds to wait between websites")
    ap.add_argument("--offset", type=int, default=-1, help="rotation position (default: changes every 6 hours)")
    ap.add_argument("--csv", default="", help="CSV file to write (default: leads_<date>.csv)")
    ap.add_argument("--import-csv", default="", help="send the businesses in this CSV (business_name, industry, country, city, website, email, phone, source_refs) to the app and stop")
    ap.add_argument("--industries", type=int, default=1, help="how many industries per run when --industry auto (rotates)")
    ap.add_argument("--workers", type=int, default=12, help="business websites checked at the same time (each site is still visited at most 3 times)")
    ap.add_argument("--budget-min", type=float, default=0, help="stop starting new cities after this many minutes, so the run ends cleanly (0 = no limit)")
    ap.add_argument("--dry-run", action="store_true", help="find and score, write the CSV, send nothing")
    args = ap.parse_args()

    countries = list(ALLOWED) if args.country.upper() == "ALL" else [c.strip().upper() for c in args.country.split(",") if c.strip()]
    for c in countries:
        if c not in ALLOWED:
            log(f"STOPPED: {c} is not one of {', '.join(ALLOWED)}")
            return 2
    app = (os.getenv("VERCEL_APP_URL") or APP_DEFAULT).strip()
    secret = (os.getenv("WEBHOOK_SECRET") or "").strip()
    if not args.dry_run and len(secret) < 16:
        log("STOPPED: WEBHOOK_SECRET is required (or use --dry-run)")
        return 2
    if args.import_csv:
        return import_csv(args.import_csv, app, secret, args.dry_run)
    offset = args.offset if args.offset >= 0 else int(time.time() // (6 * 3600))
    kinds = list(INDUSTRIES)
    industries = [kinds[(offset * max(1, args.industries) + i) % len(kinds)] for i in range(max(1, args.industries))] if args.industry == "auto" else [args.industry]
    for industry in industries:
        if industry not in INDUSTRIES:
            log(f"STOPPED: unknown industry {industry}")
            return 2
    started = time.time()

    def over() -> bool:
        return args.budget_min > 0 and (time.time() - started) / 60 >= args.budget_min
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M")
    csv_path = args.csv or f"leads_{date.today().isoformat()}.csv"
    all_leads, failed, done = [], 0, 0
    jobs = [(industry, country) for industry in industries for country in countries]
    for industry, country in jobs:
        names = list(CITIES[country])
        chosen = [args.city] if args.city else rotate(names, max(1, args.cities), offset)
        for city in chosen:
            if over():
                break
            if city not in CITIES[country]:
                log(f"{country} {city}: not in the built-in city list, left out")
                continue
            log(f"{country} / {city} / {industry}")
            try:
                found = discover(country, city, industry, max(1, min(args.limit, 200)))
            except Exception as err:
                failed += 1
                log(f"    map search failed: {str(err)[:160]}")
                continue
            done += 1
            with ThreadPoolExecutor(max_workers=max(1, min(args.workers, 32))) as pool:
                leads = list(pool.map(lambda lead: enrich(lead, args.delay), found))
            with_email = sum(1 for lead in leads if lead.get("email"))
            log(f"    {len(leads)} businesses with a website, {with_email} with a public email")
            all_leads.extend(leads)
            if leads and not args.dry_run:
                try:
                    log("    sent to the app: " + json.dumps(send(app, secret, f"{stamp}-{country.lower()}-{industry}", leads)))
                except Exception as err:
                    failed += 1
                    log(f"    sending failed: {str(err)[:160]}")
            time.sleep(3)
    if over():
        log(f"time budget of {args.budget_min:g} minutes reached: stopped starting new cities; everything found was sent")
    columns = ["business_name", "industry", "country", "region", "city", "website", "email", "email_status", "phone", "score", "source_ref"]
    new_file = not os.path.exists(csv_path)
    with open(csv_path, "a", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        if new_file:
            writer.writeheader()
        writer.writerows(all_leads)
    log(f"TOTAL: {len(all_leads)} businesses, {sum(1 for l in all_leads if l.get('email'))} with an email, {sum(1 for l in all_leads if (l.get('score') or 0) >= 50 and l.get('email'))} qualified (score 50+). Saved in {csv_path}")
    if done == 0:
        log("RESULT: FAILED - no map search worked")
        return 1
    log("RESULT: OK" + (f" ({failed} step(s) failed)" if failed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
