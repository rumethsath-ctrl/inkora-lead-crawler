"""Read published business contact addresses from Schema.org metadata."""
import html
import re
from urllib.parse import unquote, urlsplit

BUSINESS_TYPES = frozenset((
    "organization", "corporation", "localbusiness", "medicalorganization", "medicalbusiness",
    "dentist", "physician", "medicalclinic", "hospital", "healthandbeautybusiness",
    "beautysalon", "hairsalon", "dayspa", "legalservice", "attorney", "lodgingbusiness", "hotel",
    "motel", "realestateagent", "professionalservice", "homeandconstructionbusiness", "hvacbusiness",
    "plumber", "electrician", "employmentagency", "foodestablishment", "restaurant", "store",
))
ROLE = re.compile(
    r"^(?:info|contact|hello|office|reception|front[.-]?desk|support|sales|booking[s]?|"
    r"reservations|appointments|inquir(?:y|ies)|enquir(?:y|ies)|team|clinic|admin)(?:[.+_-][a-z0-9._+-]+)?$"
)
ADDRESS = re.compile(r"^([a-z0-9._%+-]{1,64})@([a-z0-9.-]{1,190}\.[a-z]{2,24})$")


def values(value):
    return value if isinstance(value, list) else [value]


def type_names(node):
    result = set()
    for value in values(node.get("@type") or node.get("type")):
        if isinstance(value, str):
            result.add(value.rsplit("/", 1)[-1].rsplit(":", 1)[-1].casefold())
    return result


def organization_emails(node):
    if not isinstance(node, dict):
        return
    fields = node.get("properties")
    if not isinstance(fields, dict):
        fields = node
    if type_names(node) & BUSINESS_TYPES:
        yield from values(fields.get("email"))
        for contact in values(fields.get("contactPoint")):
            if isinstance(contact, dict) and type_names(contact) & {"contactpoint"}:
                contact_fields = contact.get("properties", contact)
                if isinstance(contact_fields, dict):
                    yield from values(contact_fields.get("email"))


def structured_contacts(page, url):
    """Yield addresses from business nodes only, together with the published syntax."""
    from extruct import extract

    extracted = extract(page, base_url=url, syntaxes=["json-ld", "microdata"], errors="ignore")
    for syntax in ("json-ld", "microdata"):
        pending = list(extracted.get(syntax, []))
        for _ in range(1000):
            if not pending:
                break
            node = pending.pop()
            if isinstance(node, list):
                pending.extend(node)
            if not isinstance(node, dict):
                continue
            for address in organization_emails(node):
                if isinstance(address, str):
                    yield html.unescape(unquote(address)).strip().casefold().removeprefix("mailto:"), syntax
            if "@graph" in node:
                pending.extend(values(node["@graph"]))
            for key in ("mainEntity", "publisher"):
                if key in node:
                    pending.extend(values(node[key]))


def find_structured_contact(page, url, domain):
    """Return an explicitly published organizational mailbox for this business site."""
    page_host = (urlsplit(url).hostname or "").casefold().rstrip(".").removeprefix("www.")
    business_host = (domain or page_host).casefold().rstrip(".").removeprefix("www.")
    if page_host != business_host:
        return None, None
    for address, method in structured_contacts(page, url):
        match = ADDRESS.fullmatch(address)
        if match and ROLE.fullmatch(match[1]) and match[2].removeprefix("www.") == business_host:
            return address, method
    return None, None
