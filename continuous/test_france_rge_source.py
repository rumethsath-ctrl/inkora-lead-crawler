import json
import unittest
from datetime import date
from urllib.parse import parse_qs, urlencode, urlsplit
from unittest.mock import MagicMock, patch

import france_rge_source as rge


TODAY = date(2026, 12, 1)


def record(**overrides):
    return {
        "siret": "12345678900012",
        "nom_entreprise": "Example HVAC",
        "commune": "Lyon",
        "code_postal": "69001",
        "site_internet": "chauffage.example.net/",
        "domaine": "Fenêtres de toit; Pompe à chaleur : chauffage",
        "lien_date_debut": "2024-12-01",
        "lien_date_fin": "2027-12-01",
        "email": "private@example.net",
        "telephone": "+33123456789",
        **overrides,
    }


class FranceRgeTest(unittest.TestCase):
    def test_imports_only_business_website_and_official_provenance(self):
        leads, cursor, done = rge.france_rge_leads("", lambda _: {"results": [record()]}, TODAY)
        self.assertEqual((cursor, done), ("", True))
        self.assertEqual(len(leads), 1)
        lead = leads[0]
        self.assertEqual((lead["country"], lead["city"], lead["industry"]),
                         ("FR", "Lyon", "HVAC & Plumbing"))
        self.assertEqual(lead["website"], "https://chauffage.example.net/")
        self.assertEqual(lead["source_record_id"], "12345678900012")
        self.assertEqual(parse_qs(urlsplit(lead["source_ref"]).query)["siret_eq"], ["12345678900012"])
        self.assertEqual(lead["signals"]["source_license"], rge.LICENCE)
        self.assertEqual(lead["signals"]["source_record_id"], "12345678900012")
        self.assertEqual(lead["signals"]["source_qualification_start"], "2024-12-01")
        self.assertEqual(lead["signals"]["source_qualification_end"], "2027-12-01")
        self.assertNotIn("email", lead)
        self.assertNotIn("phone", lead)

    def test_rejects_expired_or_unqualified_and_nonbusiness_urls(self):
        rows = [
            record(lien_date_fin="2025-12-31"),
            record(lien_date_debut="2027-01-01"),
            record(lien_date_debut="2026-19-01"),
            record(domaine="Architecte"),
            record(site_internet=""),
            record(site_internet="https://www.pagesjaunes.fr/pros/1234"),
            record(site_internet="https://www.linkedin.com/company/example"),
            record(site_internet="http://127.0.0.1"),
            record(site_internet="http://bad user@example.net"),
        ]
        self.assertEqual(rge.france_rge_leads("", lambda _: {"results": rows}, TODAY), ([], "", True))

    def test_deduplicates_qualification_rows_and_keeps_overseas_country(self):
        rows = [record(code_postal="97410"), record(code_postal="97410", lien_date_fin="2028-01-01")]
        leads, _, _ = rge.france_rge_leads("", lambda _: {"results": rows}, TODAY)
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["country"], "RE")
        self.assertEqual(leads[0]["signals"]["source_qualification_end"], "2028-01-01")

    def test_reads_publisher_canonical_deep_pagination_link_and_retries_same_cursor(self):
        token = '"12345678900012","12345678900012",172252635202884,534619'
        next_link = f"https://data.ademe.fr{rge.CANONICAL_API_PATH}?{urlencode({'after': token})}"
        pages = {"": {"results": [record()], "next": next_link}, token: {"results": []}}
        fetch = pages.__getitem__
        result = rge.france_rge_leads("", fetch, TODAY)
        self.assertEqual(result[1:], (token, False))
        self.assertEqual(result, rge.france_rge_leads("", fetch, TODAY))
        self.assertEqual(rge.france_rge_leads(token, fetch, TODAY), ([], "", True))

    def test_rejects_external_or_stalled_cursors_and_malformed_response(self):
        for response in [
            {"results": [record()], "next": "https://redirect.invalid/lines?after=token"},
            {"results": [record()], "next": f"{rge.API}?after=token&after=duplicate"},
            {"results": [record()], "next": f"{rge.API}?after=token"},
            {"results": [], "next": f"{rge.API}?after=new-token"},
            {"results": "unavailable"},
        ]:
            with self.subTest(response=response), self.assertRaises(ValueError):
                rge.france_rge_leads("token", lambda _: response, TODAY)

    def test_constructs_fixed_endpoint_and_selects_no_mail_or_phone_fields(self):
        supplied = '"12345678900012","12345678900012",172252635202884,534619'
        with patch.object(rge, "build_opener") as opener:
            connection = MagicMock()
            opener.return_value.open.return_value.__enter__.return_value = connection
            connection.read.return_value = json.dumps({"results": []}).encode()
            self.assertEqual(rge._get_page(supplied), {"results": []})
        req = opener.return_value.open.call_args.args[0]
        self.assertTrue(req.full_url.startswith(rge.API + "?"))
        query = parse_qs(urlsplit(req.full_url).query)
        self.assertEqual(query["sort"], ["siret,_i"])
        self.assertEqual(query["after"], [supplied])
        self.assertEqual(query["site_internet_exists"], ["true"])
        self.assertIn("Pompe à chaleur : chauffage", query["domaine_in"][0])
        self.assertNotIn("email", query["select"][0])
        self.assertNotIn("telephone", query["select"][0])


if __name__ == "__main__":
    unittest.main()
