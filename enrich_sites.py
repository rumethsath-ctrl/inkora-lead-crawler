"""Website email finder: visits the websites of leads that have no email yet and sends back the email the business
publishes there (home page, contact and about pages, mailto links, Cloudflare-protected addresses, schema.org data).

    GET  <VERCEL_APP_URL>/api/agency/sites?limit=300   the next websites to visit (each is handed out once)
    POST <VERCEL_APP_URL>/api/agency/sites             {"items":[{"id","email","score","signals"}]}
    header X-Inkora-Secret: <WEBHOOK_SECRET>

Only public business websites are visited, a few pages each, with a short pause per site. Issued websites
and unconfirmed results remain in an encrypted local retry journal until the app acknowledges the batch.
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
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlparse, urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from company_enrichment import CompanyEnrichment
from oss_crawler import APP_DEFAULT, EMAIL_RE, UA, fetch, log, pick_email
from site_structured_contacts import find_structured_contact
from site_social_profiles import business_social_profiles, is_social_website

QUEUE_TIMEOUT = 90
QUEUE_RETRY_DELAY = 5
RESEARCH_RESULT_ID = re.compile(r"research:v1/[A-Z]{2}/[a-f0-9]{64}\.json\Z")
LEGACY_RESULT_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z", re.I)
PENDING_HEADER = b"INKORA-SITE-RESULTS-V1\n"
PENDING_MAX_BYTES = 8_000_000
PAGES = ("/contact", "/contact-us", "/about", "/about-us", "/team", "/our-team", "/staff", "/meet-the-team")
CF_EMAIL = re.compile(r'data-cfemail="([0-9a-fA-F]{6,200})"')
LD_EMAIL = re.compile(r'"email"\s*:\s*"(?:mailto:)?([^"\s]{3,120})"', re.I)
MAILTO = re.compile(r'mailto:([^"\'?\s>]{3,120})', re.I)
OBFUSCATED = re.compile(r"([A-Z0-9._%+-]{1,64})\s*(?:\[at\]|\(at\)|\s+at\s+)\s*([A-Z0-9-]{1,63})\s*(?:\[dot\]|\(dot\)|\s+dot\s+)\s*([A-Z]{2,24})", re.I)
LANGUAGE_TAG = re.compile(r"([a-z]{2,3})(?:-[a-z0-9]{1,8})*\Z")
UNSPECIFIED_LANGUAGES = frozenset({"mis", "mul", "und", "zxx"})


def page_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return " ".join("".join(c for c in normalized if not unicodedata.combining(c))
                    .replace("-", " ").replace("_", " ").split())


CONTACT_PAGE_NAMES = frozenset(page_name(name) for name in (
    "contact", "contact us", "get in touch", "contacto", "contáctanos", "contato", "fale conosco",
    "contactez-nous", "nous contacter", "nous joindre", "kontakt", "kontaktformular",
    "kontaktieren sie uns", "neem contact op", "contact opnemen",
    "contatti", "contattaci", "iletişim", "bize ulaşın", "επικοινωνία", "kontakt z nami",
    "контакты", "связаться с нами", "контакти", "تواصل معنا", "اتصل بنا", "お問い合わせ",
    "お問合せ", "联系我们", "聯絡我們", "聯繫我們", "联络我们", "연락처", "문의하기",
    "liên hệ", "hubungi kami", "ติดต่อเรา", "संपर्क", "हमसे संपर्क करें", "যোগাযোগ",
    "අප අමතන්න", "எங்களை தொடர்பு கொள்ள",
))


class DeclaredPageLanguage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.root_seen = False
        self.language = None

    def handle_starttag(self, tag, attrs):
        if tag != "html" or self.root_seen:
            return
        self.root_seen = True
        attributes = dict(attrs)
        declared = attributes.get("lang", attributes.get("xml:lang")) or ""
        match = LANGUAGE_TAG.fullmatch(declared.strip().lower())
        if match and match[1] not in UNSPECIFIED_LANGUAGES:
            self.language = match[1]


def declared_page_language(page: str) -> str | None:
    parser = DeclaredPageLanguage()
    try:
        parser.feed(page)
    except (AssertionError, ValueError):
        pass  # Preserve a valid declaration observed before malformed markup.
    return parser.language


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
    website_language = declared_page_language(html) if research and html else None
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
                if research:
                    website_language = declared_page_language(page) or website_language
                break
    booking = bool(re.search(r"book (now|online|an appointment)|online booking|schedule (an )?appointment|calendly|zocdoc|fresha|booksy", html, re.I))
    chat = bool(re.search(r"intercom|drift\.com|tawk\.to|livechat|zendesk|crisp\.chat|tidio|hubspot", html, re.I))
    after_hours = bool(re.search(r"after[- ]hours|closed (on )?(saturday|sunday|weekends)|leave (us )?a (message|voicemail)", html, re.I))
    score = 15 if not html else min(100, 20 + (30 if email else 0) + (10 if site.get("phone") else 0) + (0 if chat else 10) + (0 if booking else 10) + (10 if after_hours else 0))
    time.sleep(pause)
    return {"id": site["id"], "email": email, "score": score,
            "signals": {"has_chat_widget": chat, "has_online_booking": booking, "mentions_after_hours": after_hours, "website_reachable": bool(html),
                        **({"email_source_method": email_method, "email_source_url": email_source_url} if email_method else {}),
                        **({"website_language": website_language} if website_language else {}),
                        **({"social_profiles": list(social_profiles.values())} if social_profiles else {})}}


def call(app: str, secret: str, method: str, body: dict | None = None, query: str = "") -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = Request(app.rstrip("/") + "/api/agency/sites" + query, data=data, method=method,
                  headers={"X-Inkora-Secret": secret, "Content-Type": "application/json", "User-Agent": UA})
    with urlopen(req, timeout=QUEUE_TIMEOUT) as res:
        return json.loads(res.read() or b"{}")


def get_site_batch(app: str, secret: str, limit: int, deadline: float) -> dict:
    # Bound the private research storage work inside the app's hosted time limit.
    query = f"?limit={limit}&budget=compact"
    try:
        return call(app, secret, "GET", query=query)
    except HTTPError as error:
        if error.code not in (502, 503, 504) or time.time() + QUEUE_RETRY_DELAY + QUEUE_TIMEOUT >= deadline:
            raise
        # Queue ownership stays on the server; this read retry does not reset claims.
        log(f"website queue returned HTTP {error.code}; retrying once")
        time.sleep(QUEUE_RETRY_DELAY)
        return call(app, secret, "GET", query=query)


class SaveAcknowledgementError(ValueError):
    """A result batch was not completely acknowledged by the current Desk API."""


def result_kinds(items: list[dict]) -> tuple[int, int]:
    """Match the two API identifier namespaces before submitting a result batch."""
    research = legacy = 0
    seen = set()
    for item in items:
        identifier = item.get("id") if isinstance(item, dict) else None
        if not isinstance(identifier, str) or identifier in seen:
            raise SaveAcknowledgementError("result batch has a missing or duplicate identifier")
        if RESEARCH_RESULT_ID.fullmatch(identifier):
            research += 1
        elif LEGACY_RESULT_ID.fullmatch(identifier):
            legacy += 1
        else:
            raise SaveAcknowledgementError("result batch contains an unsupported identifier")
        seen.add(identifier)
    if research > 50:
        raise SaveAcknowledgementError("result batch exceeds the API's research-result limit")
    return research, legacy


def save_acknowledgement(items: list[dict], response: object) -> tuple[int, dict | None]:
    """Validate persisted-result counts without double-counting research emails.

    The API's top-level found includes research.found, but none/duplicate describe
    only legacy leads. New research acknowledgements explicitly count immutable
    replays. Older complete fresh-result responses remain compatible, while short
    old responses stay uncertain until a later run can confirm them.
    """
    expected_research, expected_legacy = result_kinds(items)
    if not isinstance(response, dict) or response.get("ok") is not True:
        raise SaveAcknowledgementError("Desk did not acknowledge a successful result save")

    def count(values: dict, name: str, default=None) -> int:
        value = values.get(name, default)
        if type(value) is not int or not 0 <= value <= len(items):
            raise SaveAcknowledgementError(f"Desk returned an invalid {name} result count")
        return value

    found = count(response, "found")
    legacy_none = count(response, "none", 0 if expected_legacy == 0 else None)
    legacy_duplicate = count(response, "duplicate", 0 if expected_legacy == 0 else None)
    raw_research = response.get("research")
    research = None
    if expected_research or raw_research is not None:
        if not isinstance(raw_research, dict):
            raise SaveAcknowledgementError("Desk omitted its research-result acknowledgement")
        research = {name: count(raw_research, name) for name in ("found", "none", "suppressed")}
        processed = sum(research.values())
        if "processed" in raw_research or "already_saved" in raw_research:
            declared = count(raw_research, "processed")
            already_saved = count(raw_research, "already_saved")
            if declared != processed + already_saved:
                raise SaveAcknowledgementError("Desk returned inconsistent research replay counts")
            processed = declared
            research.update(processed=declared, already_saved=already_saved)
        if processed != expected_research:
            raise SaveAcknowledgementError("Desk did not account for every submitted research result")
    research_found = research["found"] if research else 0
    if found < research_found or found - research_found + legacy_none + legacy_duplicate != expected_legacy:
        raise SaveAcknowledgementError("Desk did not account for every submitted legacy result")
    return found, research


def save_error_tag(error: Exception) -> str:
    """Log a useful failure class without remote bodies, contacts or credentials."""
    if isinstance(error, SaveAcknowledgementError):
        return str(error)
    if isinstance(error, HTTPError):
        return f"HTTP {error.code}"
    return type(error).__name__


class PendingResultsError(ValueError):
    """Encrypted pending results must be preserved for deliberate recovery."""


class PendingResults:
    """Atomic, authenticated retry journal; never cache plaintext business data.

    GitHub Actions caches are not private storage. AES-GCM protects cached
    contents; the existing webhook secret stays in the secret store. Domain
    separation and app-bound associated data prevent cross-purpose/target replay.
    """
    def __init__(self, path: Path, secret: str, app: str):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                   info=b"INKORA website result cache AES-GCM v1").derive(secret.encode("utf-8"))
        self.cipher = AESGCM(key)
        self.path = path
        self.aad = PENDING_HEADER + app.rstrip("/").encode("utf-8")

    @staticmethod
    def validate(items: list[dict], phase: str):
        if phase not in ("sites", "results") or not isinstance(items, list) or len(items) > 1000:
            raise PendingResultsError("Pending result state has an invalid phase or batch; keep it for recovery")
        result_kinds(items)
        if phase == "sites" and any(not isinstance(row.get("website"), str)
                                    or not row["website"].strip() or len(row["website"]) > 8192
                                    for row in items):
            raise PendingResultsError("Pending website state has an invalid website; keep it for recovery")

    def read(self) -> dict:
        if not self.path.exists():
            # An explicit empty state must also be cached, otherwise a later run
            # can fall back to a stale cache that still contains a completed batch.
            self.write([])
            return {"phase": "results", "items": []}
        with self.path.open("rb") as stream:
            encrypted = stream.read(PENDING_MAX_BYTES + 1)
        if (len(encrypted) > PENDING_MAX_BYTES or not encrypted.startswith(PENDING_HEADER)
                or len(encrypted) < len(PENDING_HEADER) + 12 + 16):
            raise PendingResultsError("Pending result state is invalid; keep it for recovery")
        encrypted = encrypted[len(PENDING_HEADER):]
        try:
            raw = self.cipher.decrypt(encrypted[:12], encrypted[12:], self.aad)
            state = json.loads(raw)
        except Exception as error:
            raise PendingResultsError("Pending results cannot be authenticated; check secret rotation or cache corruption without deleting the state") from error
        if not isinstance(state, dict) or type(state.get("version")) is not int or state["version"] not in (1, 2):
            raise PendingResultsError("Pending result state has an unsupported version; keep it for recovery")
        # The original v1 JSON payload contained only results. Keep its envelope
        # and app-bound authentication compatible when restoring an older cache.
        phase = "results" if state["version"] == 1 else state.get("phase")
        items = state.get("items")
        self.validate(items, phase)
        return {"phase": phase, "items": items}

    def write(self, items: list[dict], phase: str = "results"):
        self.validate(items, phase)
        raw = json.dumps({"version": 2, "phase": phase, "items": items},
                         separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(raw) > PENDING_MAX_BYTES - len(PENDING_HEADER) - 28:
            raise PendingResultsError("Pending result state exceeds the configured size limit")
        nonce = os.urandom(12)
        encrypted = PENDING_HEADER + nonce + self.cipher.encrypt(nonce, raw, self.aad)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".pending-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def check_pending_sites(pending: PendingResults, sites: list[dict], workers: int, pause: float,
                        providers: CompanyEnrichment | None = None) -> list[dict]:
    """Keep issued sites durable until all results replace them atomically."""
    with ThreadPoolExecutor(max_workers=workers) as pool:
        items = list(pool.map(lambda site: check(site, pause), sites))
    if providers is not None:
        providers.enrich(sites, items)
        log("company metadata gathered: " + " ".join(f"{name}={count}" for name, count in providers.saved.items()))
    pending.write(items)
    return items


def drain_pending(app: str, secret: str, pending: PendingResults, items: list[dict],
                  base_total: int = 0) -> tuple[bool, int, int]:
    """Submit each saved part once; subsequent runs recover an uncertain result."""
    confirmed = found = 0
    while items:
        part, remaining = items[:200], items[200:]
        try:
            out = call(app, secret, "POST", {"items": part})
            saved_found, research = save_acknowledgement(part, out)
        except Exception as err:
            log(f"could not confirm saved results: {save_error_tag(err)}")
            log(f"result persistence incomplete: {base_total + confirmed} websites confirmed before this batch, "
                f"{len(part)} results unconfirmed, {len(remaining)} not submitted; "
                "encrypted pending results retained for the next run; stopping without another POST or website claim")
            return False, confirmed, found
        try:
            pending.write(remaining)
        except Exception as err:
            log(f"Desk acknowledged results but the pending journal could not advance: {type(err).__name__}; "
                "stop and retain the journal for idempotent recovery")
            return False, confirmed, found
        confirmed += len(part)
        found += saved_found
        if research is not None:
            keys = ("found", "none", "suppressed") + (("processed", "already_saved") if "processed" in research else ())
            log("research contacts saved: " + " ".join(f"{key}={research[key]}" for key in keys))
        items = remaining
    return True, confirmed, found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--minutes", type=float, default=24, help="stop taking new batches after this many minutes")
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--batch", type=int, default=300)
    ap.add_argument("--pause", type=float, default=0.3, help="seconds to wait after each website")
    ap.add_argument("--company-enrichment", action="store_true", help="use the optional daily free-credit allowance")
    ap.add_argument("--pending-state", type=Path,
                    default=Path(os.getenv("INKORA_PENDING_RESULTS", ".inkora-site-state/pending.enc")),
                    help="Encrypted pending-result journal, restored and saved by the cloud workflow")
    args = ap.parse_args()
    providers = CompanyEnrichment() if args.company_enrichment else None
    secret = (os.getenv("WEBHOOK_SECRET") or "").strip()
    app = (os.getenv("VERCEL_APP_URL") or APP_DEFAULT).strip()
    if not secret:
        log("WEBHOOK_SECRET is missing")
        return 1
    try:
        pending = PendingResults(args.pending_state, secret, app)
        state = pending.read()
    except Exception as err:
        detail = str(err) if isinstance(err, PendingResultsError) else type(err).__name__
        log(f"could not open encrypted pending results: {detail}; no websites claimed")
        return 1
    if state["items"]:
        replay = state["items"]
        if state["phase"] == "sites":
            log(f"recovering {len(replay)} issued websites before any new website claim")
            try:
                # Recovery can repeat website reads, but should not repeat a provider charge.
                replay = check_pending_sites(pending, replay, args.workers, args.pause)
            except Exception as err:
                log(f"could not finish or checkpoint website checks: {type(err).__name__}; "
                    "issued websites retained for recovery, no results submitted")
                return 1
        else:
            log(f"recovering {len(replay)} pending website results before any new website claim")
        complete, total, found = drain_pending(app, secret, pending, replay)
        if complete:
            log(f"recovered: {total} website results acknowledged, {found} new emails; the next run can collect more websites")
        return 0 if complete else 1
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
            log(f"could not get websites: {save_error_tag(err)}")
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
        try:
            # Legacy IDs are claimed by GET. Record that whole issued batch
            # BEFORE crawling so a killed cloud job can recrawl the same sites.
            pending.write(sites, phase="sites")
        except Exception as err:
            log(f"could not checkpoint issued websites: {type(err).__name__}; no websites visited or results submitted, stopping")
            return 1
        try:
            # Save ALL results before the first POST, including parts not yet
            # submitted if an earlier part fails. Never leave them only in RAM.
            items = check_pending_sites(pending, sites, args.workers, args.pause, providers)
        except Exception as err:
            log(f"could not finish or checkpoint website checks: {type(err).__name__}; "
                "issued websites retained for recovery, no results submitted")
            return 1
        complete, saved_total, saved_found = drain_pending(app, secret, pending, items, total)
        total += saved_total
        found += saved_found
        if not complete:
            return 1
        log(f"checked {total} websites, {found} new emails so far ({(time.time() - started) / 60:.1f} min)")
        if batch.get("research_available") is False:
            log("returned websites were processed; research backlog remains unavailable and retained for retry")
            return 1
    log(f"done: {total} websites checked, {found} new emails")
    return 0


if __name__ == "__main__":
    sys.exit(main())
