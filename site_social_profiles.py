"""Record social channels a public business website declares for itself."""

import json
import re
from collections import deque
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from site_structured_contacts import BUSINESS_TYPES, type_names, values


MAX_PROFILES = 6
MAX_NODES = 200
SCHEMA = {"https://schema.org", "http://schema.org"}
FACEBOOK_RESERVED = {
    "events", "friends", "groups", "help", "home", "login", "marketplace", "pages",
    "people", "photos", "plugins", "privacy", "profile", "reel", "reels", "share",
    "sharer", "stories", "videos", "watch",
}
INSTAGRAM_RESERVED = {"accounts", "about", "developer", "direct", "explore", "legal", "reel", "reels", "stories"}
SOCIAL_DOMAINS = {"facebook.com", "instagram.com", "linkedin.com", "youtube.com", "youtu.be",
                  "tiktok.com", "reddit.com", "redd.it"}


class BusinessMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.pending = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and len(self.scripts) < 32:
            media = (dict(attrs).get("type") or "").strip().casefold()
            if media == "application/ld+json":
                self.pending = []

    def handle_data(self, data):
        if self.pending is not None:
            self.pending.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.pending is not None:
            self.scripts.append("".join(self.pending))
            self.pending = None


def site_host(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme in {"http", "https"} and parsed.username is None and parsed.password is None:
            if parsed.port in (None, 443 if parsed.scheme == "https" else 80):
                return (parsed.hostname or "").casefold().rstrip(".").removeprefix("www.")
    except ValueError:
        pass
    return ""


def is_social_website(url):
    host = site_host(url)
    return any(host == domain or host.endswith("." + domain) for domain in SOCIAL_DOMAINS)


def canonical_profile(value):
    if isinstance(value, dict):
        value = value.get("@id") or value.get("url")
    if not isinstance(value, str) or len(value) > 300 or re.search(r"[\s\\\x00-\x1f]", value):
        return None
    host = site_host(value)
    path = urlsplit(value).path.rstrip("/") if host else ""
    if host in {"facebook.com", "m.facebook.com", "web.facebook.com"}:
        handle = path.removeprefix("/").casefold()
        if (re.fullmatch(r"[a-z0-9](?:[a-z0-9.]{3,73})[a-z0-9]", handle)
                and handle not in FACEBOOK_RESERVED and not handle.endswith(".php")):
            return "facebook", "https://www.facebook.com/" + handle
    if host == "instagram.com":
        handle = path.removeprefix("/").casefold()
        if re.fullmatch(r"[a-z0-9_][a-z0-9_.]{0,29}", handle) and handle not in INSTAGRAM_RESERVED:
            return "instagram", "https://www.instagram.com/" + handle
    if host == "linkedin.com" and re.fullmatch(r"/company/[a-zA-Z0-9][a-zA-Z0-9-]{0,119}", path):
        return "linkedin", "https://www.linkedin.com" + path.casefold()
    if host == "youtube.com" and re.fullmatch(r"/(?:@[a-zA-Z0-9_.-]{3,30}|channel/UC[a-zA-Z0-9_-]{22})", path):
        return "youtube", "https://www.youtube.com" + path
    if host == "tiktok.com" and re.fullmatch(r"/@[a-zA-Z0-9_][a-zA-Z0-9_.]{1,23}", path):
        return "tiktok", "https://www.tiktok.com" + path.casefold()
    if host in {"reddit.com", "old.reddit.com"} and re.fullmatch(r"/r/[a-zA-Z0-9_]{3,21}", path):
        return "reddit", "https://www.reddit.com" + path.casefold()
    return None


def _schema_context(value):
    return any(isinstance(item, str) and item.rstrip("/") in SCHEMA for item in values(value))


def business_social_profiles(page, url):
    """Read attributable Organization sameAs claims from a page already fetched."""
    host = site_host(url)
    if not host or len(url) > 500 or is_social_website(url):
        return []
    parser = BusinessMetadata()
    try:
        parser.feed(page)
    except (AssertionError, ValueError):
        pass  # Keep complete metadata blocks read before any malformed markup.
    pending = deque()
    for script in parser.scripts:
        try:
            pending.append((json.loads(script), False))
        except (ValueError, RecursionError):
            continue
    results = {}
    for _ in range(MAX_NODES):
        if not pending or len(results) == MAX_PROFILES:
            break
        node, inherited = pending.popleft()
        if isinstance(node, list):
            pending.extend((member, inherited) for member in node[:MAX_NODES])
            continue
        if not isinstance(node, dict):
            continue
        scoped = inherited or _schema_context(node.get("@context"))
        pending.extend((member, scoped) for member in values(node.get("@graph"))[:MAX_NODES])
        declared = node.get("url") or node.get("@id")
        if not scoped or not isinstance(declared, str) or not type_names(node) & BUSINESS_TYPES:
            continue
        try:
            if site_host(urljoin(url, declared)) != host:
                continue
        except ValueError:
            continue
        for value in values(node.get("sameAs"))[:MAX_NODES]:
            profile = canonical_profile(value)
            if profile:
                platform, profile_url = profile
                results.setdefault(platform, {"platform": platform, "url": profile_url, "source_url": url})
    return list(results.values())
