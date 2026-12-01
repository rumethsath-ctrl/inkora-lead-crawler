"""Optional company metadata for internal research from free Apollo and Clay accounts."""

import json
import math
import os
import re
import time
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


APOLLO = "https://api.apollo.io/api/v1"
CLAY = "https://api.clay.com/public/v0"
DOMAIN = re.compile(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+\Z")
LANGUAGE = re.compile(r"[A-Za-z -]{2,30}\Z")
ROUTINE = re.compile(r"(?:function:)?[a-zA-Z0-9_-]{1,100}\Z")
RUN_ID = re.compile(r"[a-zA-Z0-9_-]{1,100}\Z")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url, auth_header, key, body=None):
    headers = {"Accept": "application/json", auth_header: key}
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    req = Request(url, data=payload, headers=headers)
    with build_opener(NoRedirect).open(req, timeout=7) as response:
        result = json.loads(response.read(256_000))
    if not isinstance(result, dict):
        raise ValueError("Expected an object from the enrichment provider")
    return result


def company_domain(website):
    try:
        host = urlsplit(website).hostname
        domain = (host or "").lower().removeprefix("www.").rstrip(".")
    except (TypeError, ValueError):
        return None
    if DOMAIN.fullmatch(domain) and len(domain) <= 253:
        return domain
    return None


def company_metadata(provider, record):
    result = {}
    industry = record.get("industry")
    if isinstance(industry, str):
        industry = " ".join(industry.split())[:100]
        if industry:
            result["industry"] = industry
    languages = record.get("languages")
    if isinstance(languages, list):
        values = [value.strip() for value in languages if isinstance(value, str) and LANGUAGE.fullmatch(value.strip())]
        if values:
            result["languages"] = list(dict.fromkeys(values))[:8]
    return {"provider": provider, **result} if result else None


def apollo_company(key, domain):
    response = request_json(APOLLO + "/organizations/enrich?" + urlencode({"domain": domain}), "x-api-key", key)
    record = response.get("organization")
    if not isinstance(record, dict):
        return None
    primary_domain = record.get("primary_domain")
    if not isinstance(primary_domain, str) or primary_domain.lower().removeprefix("www.").rstrip(".") != domain:
        return None
    return company_metadata("apollo", record)


def clay_company(key, routine, domain):
    balance = request_json(CLAY + "/credits/balance", "clay-api-key", key)
    # A configured routine must use at most two data credits and one action per domain.
    available = balance.get("balance")
    actions = balance.get("action_execution_balance")
    owner = balance.get("user")
    owner_balance = owner.get("balance") if isinstance(owner, dict) else None
    if not covers(available, 2) or not covers(actions, 1):
        return None
    if owner_balance is not None and not covers(owner_balance, 2):
        return None
    started = request_json(
        CLAY + "/routines/" + quote(routine, safe=":") + "/run", "clay-api-key", key,
        {"items": [{"id": "company", "inputs": {"domain": domain}}]},
    )
    run_id = started.get("routine_run_id")
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        return None
    for _ in range(3):
        time.sleep(2)
        result = request_json(CLAY + f"/routines/run/{run_id}/results", "clay-api-key", key)
        if result.get("status") != "complete":
            continue
        for item in result.get("data") or []:
            if isinstance(item, dict) and item.get("id") == "company" and item.get("status") == "complete":
                record = item.get("result")
                return company_metadata("clay", record) if isinstance(record, dict) else None
        return None
    return None


def covers(balance, amount):
    return type(balance) in (int, float) and math.isfinite(balance) and balance >= amount


class CompanyEnrichment:
    """One scheduled run can try two Apollo domains and one Clay domain at most."""

    def __init__(self, environ=os.environ):
        self.providers = []
        self.domains = set()
        self.saved = {"apollo": 0, "clay": 0}
        apollo_key = environ.get("APOLLO_API_KEY", "").strip()
        clay_key = environ.get("CLAY_PUBLIC_API_KEY", "").strip()
        routine = environ.get("INKORA_CLAY_COMPANY_ROUTINE_ID", "").strip()
        if clay_key and ROUTINE.fullmatch(routine):
            self.providers.append(("clay", lambda domain: clay_company(clay_key, routine, domain)))
        if apollo_key:
            self.providers.extend([("apollo", lambda domain: apollo_company(apollo_key, domain))] * 2)

    def enrich(self, sites, results):
        for site, result in zip(sites, results):
            if not self.providers:
                return
            if not str(site["id"]).startswith("research:") or not result["signals"].get("website_reachable"):
                continue
            domain = company_domain(site.get("website"))
            if not domain or domain in self.domains:
                continue
            self.domains.add(domain)
            provider, lookup = self.providers.pop(0)
            try:
                enrichment = lookup(domain)
            except (OSError, ValueError, TypeError, UnicodeError):
                # Never log the response, request URL, key or prospect data.
                continue
            if enrichment:
                result["signals"]["company_enrichment"] = enrichment
                self.saved[provider] += 1
