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
from collections.abc import Iterator
from datetime import date, datetime, timezone
from urllib.parse import quote, urljoin, urlparse, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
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
    "restaurant": ['["amenity"="restaurant"]', '["amenity"="cafe"]', '["amenity"="fast_food"]'],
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


# More cities, as centres; each becomes a box of about 25 x 25 km. With one new set of cities every run (every 30 min)
# the crawler goes round all of them in turn.
_MORE = {
    "US": [("Fort Worth",32.75,-97.33,"TX","America/Chicago"),("Columbus",39.96,-82.99,"OH","America/New_York"),("Charlotte",35.23,-80.84,"NC","America/New_York"),
           ("Indianapolis",39.77,-86.16,"IN","America/Indiana/Indianapolis"),("Seattle",47.61,-122.33,"WA","America/Los_Angeles"),("Denver",39.74,-104.99,"CO","America/Denver"),
           ("Washington",38.91,-77.04,"DC","America/New_York"),("Boston",42.36,-71.06,"MA","America/New_York"),("Nashville",36.16,-86.78,"TN","America/Chicago"),
           ("El Paso",31.76,-106.49,"TX","America/Denver"),("Detroit",42.33,-83.05,"MI","America/Detroit"),("Oklahoma City",35.47,-97.52,"OK","America/Chicago"),
           ("Portland",45.52,-122.68,"OR","America/Los_Angeles"),("Las Vegas",36.17,-115.14,"NV","America/Los_Angeles"),("Memphis",35.15,-90.05,"TN","America/Chicago"),
           ("Louisville",38.25,-85.76,"KY","America/Kentucky/Louisville"),("Baltimore",39.29,-76.61,"MD","America/New_York"),("Milwaukee",43.04,-87.91,"WI","America/Chicago"),
           ("Albuquerque",35.08,-106.65,"NM","America/Denver"),("Tucson",32.22,-110.97,"AZ","America/Phoenix"),("Fresno",36.74,-119.79,"CA","America/Los_Angeles"),
           ("Sacramento",38.58,-121.49,"CA","America/Los_Angeles"),("Kansas City",39.10,-94.58,"MO","America/Chicago"),("Mesa",33.42,-111.83,"AZ","America/Phoenix"),
           ("Atlanta",33.75,-84.39,"GA","America/New_York"),("Omaha",41.26,-95.94,"NE","America/Chicago"),("Colorado Springs",38.83,-104.82,"CO","America/Denver"),
           ("Raleigh",35.78,-78.64,"NC","America/New_York"),("Long Beach",33.77,-118.19,"CA","America/Los_Angeles"),("Virginia Beach",36.85,-75.98,"VA","America/New_York"),
           ("Minneapolis",44.98,-93.27,"MN","America/Chicago"),("Tampa",27.95,-82.46,"FL","America/New_York"),("Tulsa",36.15,-95.99,"OK","America/Chicago"),
           ("Arlington",32.74,-97.11,"TX","America/Chicago"),("New Orleans",29.95,-90.07,"LA","America/Chicago"),("Wichita",37.69,-97.34,"KS","America/Chicago"),
           ("Cleveland",41.50,-81.69,"OH","America/New_York"),("Bakersfield",35.37,-119.02,"CA","America/Los_Angeles"),("Aurora",39.73,-104.83,"CO","America/Denver"),
           ("Anaheim",33.84,-117.91,"CA","America/Los_Angeles"),("Honolulu",21.31,-157.86,"HI","Pacific/Honolulu"),("Santa Ana",33.75,-117.87,"CA","America/Los_Angeles"),
           ("Riverside",33.95,-117.40,"CA","America/Los_Angeles"),("Corpus Christi",27.80,-97.40,"TX","America/Chicago"),("Lexington",38.04,-84.50,"KY","America/New_York"),
           ("Pittsburgh",40.44,-80.00,"PA","America/New_York"),("Anchorage",61.22,-149.90,"AK","America/Anchorage"),("Stockton",37.96,-121.29,"CA","America/Los_Angeles"),
           ("Cincinnati",39.10,-84.51,"OH","America/New_York"),("St. Paul",44.95,-93.09,"MN","America/Chicago"),("Toledo",41.65,-83.54,"OH","America/New_York"),
           ("Greensboro",36.07,-79.79,"NC","America/New_York"),("Newark",40.74,-74.17,"NJ","America/New_York"),("Plano",33.02,-96.70,"TX","America/Chicago"),
           ("Henderson",36.04,-114.98,"NV","America/Los_Angeles"),("Lincoln",40.81,-96.70,"NE","America/Chicago"),("Buffalo",42.89,-78.88,"NY","America/New_York"),
           ("Jersey City",40.73,-74.08,"NJ","America/New_York"),("Fort Wayne",41.08,-85.14,"IN","America/Indiana/Indianapolis"),("St. Louis",38.63,-90.20,"MO","America/Chicago"),
           ("Orlando",28.54,-81.38,"FL","America/New_York"),("Chandler",33.31,-111.84,"AZ","America/Phoenix"),("Madison",43.07,-89.40,"WI","America/Chicago"),
           ("Durham",35.99,-78.90,"NC","America/New_York"),("Lubbock",33.58,-101.86,"TX","America/Chicago"),("Laredo",27.53,-99.49,"TX","America/Chicago"),
           ("Reno",39.53,-119.81,"NV","America/Los_Angeles"),("Boise",43.62,-116.20,"ID","America/Boise"),("Richmond",37.54,-77.44,"VA","America/New_York"),
           ("Spokane",47.66,-117.43,"WA","America/Los_Angeles"),("Des Moines",41.59,-93.62,"IA","America/Chicago"),("Birmingham",33.52,-86.80,"AL","America/Chicago"),
           ("Rochester",43.16,-77.61,"NY","America/New_York"),("Salt Lake City",40.76,-111.89,"UT","America/Denver"),("Grand Rapids",42.96,-85.67,"MI","America/Detroit"),
           ("Tallahassee",30.44,-84.28,"FL","America/New_York"),("Huntsville",34.73,-86.59,"AL","America/Chicago"),("Knoxville",35.96,-83.92,"TN","America/New_York"),
           ("Worcester",42.26,-71.80,"MA","America/New_York"),("Providence",41.82,-71.41,"RI","America/New_York"),("Chattanooga",35.05,-85.31,"TN","America/New_York"),
           ("Fort Lauderdale",26.12,-80.14,"FL","America/New_York"),("Charleston",32.78,-79.93,"SC","America/New_York"),("Savannah",32.08,-81.09,"GA","America/New_York"),
           ("Albany",42.65,-73.76,"NY","America/New_York"),("Hartford",41.76,-72.69,"CT","America/New_York"),("Little Rock",34.75,-92.29,"AR","America/Chicago"),
           ("Jackson",32.30,-90.18,"MS","America/Chicago"),("Sioux Falls",43.54,-96.73,"SD","America/Chicago"),("Fargo",46.88,-96.79,"ND","America/Chicago"),
           ("Billings",45.78,-108.50,"MT","America/Denver"),("Cheyenne",41.14,-104.82,"WY","America/Denver"),("Burlington",44.48,-73.21,"VT","America/New_York"),
           ("Manchester NH",42.99,-71.46,"NH","America/New_York"),("Portland ME",43.66,-70.26,"ME","America/New_York"),("Wilmington",39.74,-75.55,"DE","America/New_York"),
           ("Scottsdale",33.49,-111.93,"AZ","America/Phoenix"),("Irvine",33.68,-117.83,"CA","America/Los_Angeles"),("Naples",26.14,-81.79,"FL","America/New_York"),
           ("Sarasota",27.34,-82.53,"FL","America/New_York"),("Boca Raton",26.37,-80.13,"FL","America/New_York"),("Ann Arbor",42.28,-83.74,"MI","America/Detroit")],
    "GB": [("Leeds",53.80,-1.55,"England","Europe/London"),("Sheffield",53.38,-1.47,"England","Europe/London"),("Bradford",53.80,-1.76,"England","Europe/London"),
           ("Edinburgh",55.95,-3.19,"Scotland","Europe/London"),("Liverpool",53.41,-2.98,"England","Europe/London"),("Bristol",51.45,-2.59,"England","Europe/London"),
           ("Cardiff",51.48,-3.18,"Wales","Europe/London"),("Leicester",52.64,-1.13,"England","Europe/London"),("Coventry",52.41,-1.51,"England","Europe/London"),
           ("Nottingham",52.95,-1.15,"England","Europe/London"),("Newcastle upon Tyne",54.98,-1.61,"England","Europe/London"),("Belfast",54.60,-5.93,"Northern Ireland","Europe/London"),
           ("Brighton",50.82,-0.14,"England","Europe/London"),("Hull",53.74,-0.33,"England","Europe/London"),("Plymouth",50.38,-4.14,"England","Europe/London"),
           ("Stoke-on-Trent",53.00,-2.18,"England","Europe/London"),("Wolverhampton",52.59,-2.13,"England","Europe/London"),("Derby",52.92,-1.48,"England","Europe/London"),
           ("Southampton",50.91,-1.40,"England","Europe/London"),("Portsmouth",50.82,-1.09,"England","Europe/London"),("Aberdeen",57.15,-2.09,"Scotland","Europe/London"),
           ("Swansea",51.62,-3.94,"Wales","Europe/London"),("Milton Keynes",52.04,-0.76,"England","Europe/London"),("Reading",51.45,-0.97,"England","Europe/London"),
           ("Oxford",51.75,-1.26,"England","Europe/London"),("Cambridge",52.21,0.12,"England","Europe/London"),("York",53.96,-1.08,"England","Europe/London"),
           ("Norwich",52.63,1.30,"England","Europe/London"),("Exeter",50.72,-3.53,"England","Europe/London"),("Dundee",56.46,-2.97,"Scotland","Europe/London")],
    "AU": [("Hobart",-42.88,147.33,"TAS","Australia/Hobart"),("Darwin",-12.46,130.84,"NT","Australia/Darwin"),("Sunshine Coast",-26.65,153.07,"QLD","Australia/Brisbane"),
           ("Wollongong",-34.42,150.89,"NSW","Australia/Sydney"),("Geelong",-38.15,144.36,"VIC","Australia/Melbourne"),("Townsville",-19.26,146.82,"QLD","Australia/Brisbane"),
           ("Cairns",-16.92,145.77,"QLD","Australia/Brisbane"),("Toowoomba",-27.56,151.95,"QLD","Australia/Brisbane"),("Ballarat",-37.56,143.85,"VIC","Australia/Melbourne"),
           ("Bendigo",-36.76,144.28,"VIC","Australia/Melbourne"),("Launceston",-41.43,147.14,"TAS","Australia/Hobart"),("Mackay",-21.14,149.19,"QLD","Australia/Brisbane"),
           ("Parramatta",-33.81,151.00,"NSW","Australia/Sydney"),("Penrith",-33.75,150.69,"NSW","Australia/Sydney")],
    "CA": [("Quebec City",46.81,-71.21,"QC","America/Toronto"),("Hamilton",43.26,-79.87,"ON","America/Toronto"),("Brampton",43.73,-79.76,"ON","America/Toronto"),
           ("Surrey",49.19,-122.85,"BC","America/Vancouver"),("Laval",45.61,-73.71,"QC","America/Toronto"),("Halifax",44.65,-63.58,"NS","America/Halifax"),
           ("London ON",42.98,-81.25,"ON","America/Toronto"),("Markham",43.86,-79.34,"ON","America/Toronto"),("Vaughan",43.84,-79.50,"ON","America/Toronto"),
           ("Gatineau",45.48,-75.70,"QC","America/Toronto"),("Saskatoon",52.13,-106.67,"SK","America/Regina"),("Kitchener",43.45,-80.49,"ON","America/Toronto"),
           ("Burnaby",49.25,-122.98,"BC","America/Vancouver"),("Windsor",42.31,-83.04,"ON","America/Toronto"),("Regina",50.45,-104.61,"SK","America/Regina"),
           ("Richmond BC",49.17,-123.14,"BC","America/Vancouver"),("Oakville",43.47,-79.69,"ON","America/Toronto"),("Burlington ON",43.33,-79.80,"ON","America/Toronto"),
           ("Oshawa",43.90,-78.86,"ON","America/Toronto"),("Victoria",48.43,-123.37,"BC","America/Vancouver"),("Kelowna",49.89,-119.50,"BC","America/Vancouver"),
           ("St. John's",47.56,-52.71,"NL","America/St_Johns"),("Barrie",44.39,-79.69,"ON","America/Toronto"),("Kingston",44.23,-76.49,"ON","America/Toronto")],
    "AE": [("Ras Al Khaimah",25.79,55.94,"Ras Al Khaimah","Asia/Dubai"),("Fujairah",25.12,56.33,"Fujairah","Asia/Dubai"),("Umm Al Quwain",25.56,55.55,"Umm Al Quwain","Asia/Dubai")],
}
for _cc, _rows in _MORE.items():
    for _name, _lat, _lon, _region, _tz in _rows:
        CITIES[_cc].setdefault(_name, (round(_lat - 0.11, 3), round(_lon - 0.14, 3), round(_lat + 0.11, 3), round(_lon + 0.14, 3), _region, _tz))

EMAIL_RE = re.compile(r"[A-Z0-9][A-Z0-9._%+-]{0,63}@[A-Z0-9][A-Z0-9.-]{0,190}\.[A-Z]{2,24}", re.I)
BAD_EMAIL = re.compile(r"\.(png|jpe?g|gif|webp|svg|css|js)$|@(sentry|example|domain|email|yourdomain|sentry-next|wixpress)\.|^(noreply|no-reply|donotreply|user|name|email|your|you|test|abuse|postmaster|privacy|dpo|webmaster)@|@\d|u003e", re.I)
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "aol.com", "live.com", "me.com", "msn.com", "yahoo.co.uk", "hotmail.co.uk", "btinternet.com", "bigpond.com"}
CONTACT_LINK = re.compile(r"href=[\"']([^\"'#]{1,200})[\"'][^>]*>[^<]{0,40}(contact|get in touch|about)", re.I)
GOOD_LOCAL = ("info", "hello", "contact", "reception", "office", "enquiries", "inquiries", "admin", "appointments", "bookings", "team", "frontdesk", "mail", "practice", "clinic")


def log(text: str) -> None:
    print(text, flush=True)


class SameSiteWebsiteRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        def hostname(value):
            parts = urlsplit(value)
            if parts.scheme not in {"http", "https"} or parts.username is not None or parts.password is not None:
                return ""
            if parts.port not in (None, 443 if parts.scheme == "https" else 80):
                return ""
            return (parts.hostname or "").casefold().rstrip(".").removeprefix("www.")

        try:
            source = hostname(req.full_url)
            if not source or hostname(newurl) != source:
                return None
        except ValueError:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, timeout: int = 15, limit: int = 600_000, *, same_site: bool = False) -> str:
    req = Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "en"})
    open_url = build_opener(SameSiteWebsiteRedirects()).open if same_site else urlopen
    with open_url(req, timeout=timeout) as res:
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


class RejectLeadRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The webhook credential belongs only on the configured INKORA endpoint.
        return None


def send(app: str, secret: str, batch: str, leads: list[dict], source: str = "oss_crawler") -> dict:
    keep = ("business_name", "website", "email", "email_status", "country", "region", "city", "timezone", "industry", "phone", "score", "signals", "source_ref")
    rows = [{k: lead[k] for k in keep if lead.get(k) not in (None, "")} for lead in leads]
    total = {"received": 0, "inserted": 0, "updated": 0, "outside_markets": 0, "invalid": 0, "suppressed": 0}
    opener = build_opener(RejectLeadRedirects())
    for i in range(0, len(rows), 500):
        page = rows[i:i + 500]
        body = json.dumps({"source": source, "crawl_batch": batch, "leads": page}).encode()
        req = Request(app.rstrip("/") + "/api/agency/leads", data=body, method="POST", headers={"X-Inkora-Secret": secret, "Content-Type": "application/json", "User-Agent": UA})
        with opener.open(req, timeout=60) as res:
            answer = json.loads(res.read().decode() or "{}")
        if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("received") != len(page):
            raise RuntimeError("INKORA lead intake did not acknowledge the complete batch")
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


def crawl_jobs(countries: list[str], industries: list[str], city: str, count: int, offset: int) -> Iterator[tuple[str, str, str]]:
    """Visit the same city position across countries before starting the next position."""
    if not countries:
        return
    first = offset % len(countries)
    ordered = countries[first:] + countries[:first]
    cities = {country: [city] if city else rotate(list(CITIES[country]), count, offset) for country in ordered}
    for position in range(max(map(len, cities.values()), default=0)):
        for industry in industries:
            for country in ordered:
                if position < len(cities[country]):
                    yield country, cities[country][position], industry


def main() -> int:
    ap = argparse.ArgumentParser(description="Find local business leads from OpenStreetMap and send them to the Inkorareceptionist app.")
    ap.add_argument("--country", default="ALL", help="US, GB, AU, CA, AE or ALL")
    ap.add_argument("--industry", default="auto", help="one of: " + ", ".join(INDUSTRIES) + ", or auto (rotates)")
    ap.add_argument("--city", default="", help="one city name (default: rotate through the built-in list)")
    ap.add_argument("--cities", type=int, default=2, help="how many cities per country in this run")
    ap.add_argument("--limit", type=int, default=25, help="businesses per city")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds to wait between websites")
    ap.add_argument("--offset", type=int, default=-1, help="rotation position (default: changes every 30 minutes)")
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
    offset = args.offset if args.offset >= 0 else int(time.time() // 1800)   # a new set of cities every run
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
    for country, city, industry in crawl_jobs(countries, industries, args.city, max(1, args.cities), offset):
        if over():
            log(f"time budget of {args.budget_min:g} minutes reached: stopped before starting another city")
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
