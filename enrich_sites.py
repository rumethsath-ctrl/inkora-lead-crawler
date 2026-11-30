"""Website email finder: visits the websites of leads that have no email yet and sends back the email the business
publishes there (home page, contact and about pages, mailto links, Cloudflare-protected addresses, schema.org data).

    GET  <VERCEL_APP_URL>/api/agency/sites?limit=300   the next websites to visit (each is handed out once)
    POST <VERCEL_APP_URL>/api/agency/sites             {"items":[{"id","email","score","signals"}]}
    header X-Inkora-Secret: <WEBHOOK_SECRET>

Only public business websites are visited, a few pages each, with a short pause per site. Nothing is stored here.
Usage:  python enrich_sites.py --minutes 24 --workers 24
Environment: WEBHOOK_SECRET (required), VERCEL_APP_URL (optional).
Licence: All rights reserved (see LICENSE). Not for use outside Inkora Desk without written permission.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urljoin, urlparse, urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from oss_crawler import APP_DEFAULT, EMAIL_RE, UA, fetch, log, pick_email
from site_structured_contacts import find_structured_contact
from site_social_profiles import business_social_profiles, is_social_website

QUEUE_TIMEOUT = 90
QUEUE_RETRY_DELAY = 5
PAGES = ("/contact", "/contact-us", "/about", "/about-us", "/team", "/our-team", "/staff", "/meet-the-team")
CF_EMAIL = re.compile(r'data-cfemail="([0-9a-fA-F]{6,200})"')
LD_EMAIL = re.compile(r'"email"\s*:\s*"(?:mailto:)?([^"\s]{3,120})"', re.I)
MAILTO = re.compile(r'mailto:([^"\'?\s>]{3,120})', re.I)
OBFUSCATED = re.compile(r"([A-Z0-9._%+-]{1,64})\s*(?:\[at\]|\(at\)|\s+at\s+)\s*([A-Z0-9-]{1,63})\s*(?:\[dot\]|\(dot\)|\s+dot\s+)\s*([A-Z]{2,24})", re.I)


def page_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return " ".join("".join(c for c in normalized if not unicodedata.combining(c))
                    .replace("-", " ").replace("_", " ").split())


CONTACT_PAGE_NAMES = frozenset(page_name(name) for name in (
    "contact", "contact us", "get in touch", "contacto", "contáctanos", "contato", "fale conosco",
    "contactez-nous", "nous contacter", "kontakt", "kontaktieren sie uns", "neem contact op",
    "contatti", "contattaci", "iletişim", "bize ulaşın", "επικοινωνία", "kontakt z nami",
    "контакты", "связаться с нами", "контакти", "تواصل معنا", "اتصل بنا", "お問い合わせ",
    "お問合せ", "联系我们", "聯絡我們", "聯繫我們", "联络我们", "연락처", "문의하기",
    "liên hệ", "hubungi kami", "ติดต่อเรา", "संपर्क", "हमसे संपर्क करें", "যোগাযোগ",
))


class ContactPageLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.href = None
        self.label = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            attributes = dict(attrs)
            self.href = attributes.get("href")
            self.label = [attributes.get("aria-label") or ""]

    def handle_data(self, data):
        if self.href is not None:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            self.links.append((self.href, page_name("".join(self.label[1:])), page_name(self.label[0])))
            self.href = None
            self.label = []


def local_contact_pages(page: str, website: str) -> list[str]:
    parser = ContactPageLinks()
    try:
        parser.feed(page)
    except (AssertionError, ValueError):
        pass  # Preserve collected links and let the fixed path fallback continue.
    base = urlsplit(website)
    host = (base.hostname or "").rstrip(".").removeprefix("www.")
    contact = []
    about = []
    for href, label, aria_label in parser.links:
        try:
            target = urlsplit(urljoin(website, href))
            target_host = (target.hostname or "").rstrip(".").removeprefix("www.")
            if target.scheme not in ("http", "https") or target_host != host or not host:
                continue
            if target.username is not None or target.password is not None:
                continue
            if target.port not in (None, 443 if target.scheme == "https" else 80):
                continue
        except ValueError:
            continue
        segments = [part for part in unquote(target.path).split("/") if part]
        slug = re.sub(r"\.(?:html?|php|aspx?)$", "", segments[-1] if segments else "", flags=re.I)
        if slug.casefold() == "index" and len(segments) > 1:
            slug = segments[-2]
        names = {label, aria_label, page_name(slug)}
        url = target._replace(path=quote(target.path, safe="/%:@!$&'()*+,;="),
                              query=quote(target.query, safe="/%?:@!$&'()*+,;="),
                              fragment="").geturl()
        if url == base._replace(fragment="").geturl():
            continue
        if names & CONTACT_PAGE_NAMES or re.search(r"\b(?:contact|get in touch)\b", label):
            contact.append(url)
        elif names & {"about", "about us"} or re.search(r"\babout\b", label):
            about.append(url)
    return list(dict.fromkeys(contact + about))


def cf_decode(hexstr: str) -> str:
    try:
        key = int(hexstr[:2], 16)
        return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))
    except ValueError:
        return ""


def emails_in(html: str) -> list[str]:
    text = html.replace("%40", "@").replace("&#64;", "@").replace("&#x40;", "@")
    found = [m for m in MAILTO.findall(text)]
    found += [cf_decode(h) for h in CF_EMAIL.findall(html)]
    found += LD_EMAIL.findall(text)
    found += EMAIL_RE.findall(text)
    found += [f"{a}@{b}.{c}" for a, b, c in OBFUSCATED.findall(text)]
    return [e for e in found if "@" in e]


def find_page_email(page: str, url: str, domain: str) -> tuple[str | None, str | None]:
    try:
        email, syntax = find_structured_contact(page, url, domain)
        if email:
            return email, "schema_org_" + syntax.replace("-", "_")
    except (ImportError, ValueError, TypeError, RecursionError):
        pass
    email = pick_email(emails_in(page), domain)
    return email, "public_website" if email else None


def check(site: dict, pause: float) -> dict:
    website, domain = site.get("website") or "", (site.get("domain") or "").lower()
    if not website.startswith(("http://", "https://")):
        website = "https://" + website.lstrip("/")
    if not domain:
        domain = urlparse(website).hostname or ""
        domain = domain[4:] if domain.startswith("www.") else domain
    research = str(site["id"]).startswith("research:")
    social_profiles = {}
    def site_page(url: str, timeout: int) -> str:
        if not research:
            return fetch(url, timeout)
        if is_social_website(url):
            return ""
        page = fetch(url, timeout, same_site=True)
        for profile in business_social_profiles(page, url):
            social_profiles.setdefault(profile["platform"], profile)
        return page

    html, email = "", None
    try:
        html = site_page(website, 12)
    except Exception:
        html = ""
    email, email_method = find_page_email(html, website, domain) if html else (None, None)
    email_source_url = website if email else None
    if not email and html:
        targets = local_contact_pages(html, website)
        targets.extend(urljoin(website, path) for path in PAGES)
        seen = set()
        for url in targets:
            if url in seen or len(seen) >= 4:
                continue
            seen.add(url)
            try:
                page = site_page(url, 10)
            except Exception:
                continue
            html += page
            email, email_method = find_page_email(page, url, domain)
            if email:
                email_source_url = url
                break
    booking = bool(re.search(r"book (now|online|an appointment)|online booking|schedule (an )?appointment|calendly|zocdoc|fresha|booksy", html, re.I))
    chat = bool(re.search(r"intercom|drift\.com|tawk\.to|livechat|zendesk|crisp\.chat|tidio|hubspot", html, re.I))
    after_hours = bool(re.search(r"after[- ]hours|closed (on )?(saturday|sunday|weekends)|leave (us )?a (message|voicemail)", html, re.I))
    score = 15 if not html else min(100, 20 + (30 if email else 0) + (10 if site.get("phone") else 0) + (0 if chat else 10) + (0 if booking else 10) + (10 if after_hours else 0))
    time.sleep(pause)
    return {"id": site["id"], "email": email, "score": score,
            "signals": {"has_chat_widget": chat, "has_online_booking": booking, "mentions_after_hours": after_hours, "website_reachable": bool(html),
                        **({"email_source_method": email_method, "email_source_url": email_source_url} if email_method else {}),
                        **({"social_profiles": list(social_profiles.values())} if social_profiles else {})}}


def call(app: str, secret: str, method: str, body: dict | None = None, query: str = "") -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = Request(app.rstrip("/") + "/api/agency/sites" + query, data=data, method=method,
                  headers={"X-Inkora-Secret": secret, "Content-Type": "application/json", "User-Agent": UA})
    with urlopen(req, timeout=QUEUE_TIMEOUT) as res:
        return json.loads(res.read() or b"{}")


def get_site_batch(app: str, secret: str, limit: int, deadline: float) -> dict:
    query = f"?limit={limit}"
    try:
        return call(app, secret, "GET", query=query)
    except HTTPError as error:
        if error.code not in (502, 503, 504) or time.time() + QUEUE_RETRY_DELAY + QUEUE_TIMEOUT >= deadline:
            raise
        # The server retains temporarily claimed websites for its existing lease recovery.
        log(f"website queue returned HTTP {error.code}; retrying once")
        time.sleep(QUEUE_RETRY_DELAY)
        return call(app, secret, "GET", query=query)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--minutes", type=float, default=24, help="stop taking new batches after this many minutes")
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--batch", type=int, default=300)
    ap.add_argument("--pause", type=float, default=0.3, help="seconds to wait after each website")
    args = ap.parse_args()
    secret = (os.getenv("WEBHOOK_SECRET") or "").strip()
    app = (os.getenv("VERCEL_APP_URL") or APP_DEFAULT).strip()
    if not secret:
        log("WEBHOOK_SECRET is missing")
        return 1
    started, total, found = time.time(), 0, 0
    deadline = started + args.minutes * 60
    while time.time() < deadline:
        try:
            batch = get_site_batch(app, secret, args.batch, deadline)
            if not isinstance(batch, dict) or batch.get("ok") is False:
                raise ValueError("website queue unavailable")
            sites = batch.get("sites") or []
            backlog = batch.get("research_backlog")
            if isinstance(backlog, dict):
                summary = []
                for key in ("scanned", "recorded", "checked", "promoted", "existing", "missing_originals", "failed", "held_released"):
                    value = backlog.get(key)
                    if type(value) is int and value >= 0:
                        summary.append(f"{key}={value}")
                for key in ("backfill_complete", "pending", "deferred"):
                    if type(backlog.get(key)) is bool:
                        summary.append(f"{key}={str(backlog[key]).lower()}")
                if summary:
                    log("research backlog: " + " ".join(summary))
        except Exception as err:
            log(f"could not get websites: {err}")
            return 1
        if not sites:
            if batch.get("research_available") is False:
                log("research backlog unavailable; retained work will be retried by the next cloud run")
                return 1
            if batch.get("research_pending") is True:
                # A bounded historical page may have no restaurant matches. Keep
                # advancing the durable backlog within this job's existing budget.
                log("research backlog is still being scanned; continuing without sending email")
                time.sleep(min(3, max(0, args.minutes * 60 - (time.time() - started))))
                continue
            deferred = batch.get("research_deferred")
            if deferred is True or (type(deferred) is int and deferred > 0):
                count = str(deferred) + " " if type(deferred) is int else ""
                log(f"no websites left to check now; {count}research backlog items retained for retry")
                break
            log("no websites left to check")
            break
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            items = list(pool.map(lambda s: check(s, args.pause), sites))
        for i in range(0, len(items), 200):
            try:
                out = call(app, secret, "POST", {"items": items[i:i + 200]})
                found += int(out.get("found") or 0)
                research = out.get("research")
                if isinstance(research, dict):
                    summary = []
                    for key in ("found", "none", "suppressed"):
                        value = research.get(key)
                        summary.append(f"{key}={value if type(value) is int and value >= 0 else 'unknown'}")
                    log("research contacts saved: " + " ".join(summary))
            except Exception as err:
                log(f"could not save results: {err}")
        total += len(items)
        log(f"checked {total} websites, {found} new emails so far ({(time.time() - started) / 60:.1f} min)")
        if batch.get("research_available") is False:
            log("returned websites were processed; research backlog remains unavailable and retained for retry")
            return 1
    log(f"done: {total} websites checked, {found} new emails")
    return 0


if __name__ == "__main__":
    sys.exit(main())
