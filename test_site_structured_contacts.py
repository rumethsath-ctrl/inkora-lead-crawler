import unittest
from unittest.mock import patch

from enrich_sites import find_page_email
from site_structured_contacts import find_structured_contact


class WebsiteFinderTests(unittest.TestCase):
    def test_json_ld_organization_contact(self):
        page = """<script type="application/ld+json">
            {"@context":"https://schema.org","@graph":[
              {"@type":"Person","email":"contact@clinic.example.org"},
              {"@type":"Dentist","contactPoint":{
                "@type":"ContactPoint","email":"mailto:appointments@clinic.example.org"
              }}
            ]}
            </script>"""
        self.assertEqual(
            find_page_email(page, "https://clinic.example.org/", "clinic.example.org"),
            ("appointments@clinic.example.org", "schema_org_json_ld"),
        )

    def test_microdata_email(self):
        page = """<div itemscope itemtype="https://schema.org/Hotel">
          <a itemprop="email" href="mailto:reservations@hotel.example.org">Reservations</a>
          </div>"""
        self.assertEqual(
            find_structured_contact(page, "https://hotel.example.org/", "hotel.example.org"),
            ("reservations@hotel.example.org", "microdata"),
        )

    def test_structured_path_ignores_individual_and_unrelated_host(self):
        page = """<script type="application/ld+json">
            {"@context":"https://schema.org","@type":"LocalBusiness",
             "email":["owner.name@firm.example.org", "info@unrelated.example.org"]}
            </script>"""
        self.assertEqual(
            find_structured_contact(page, "https://firm.example.org/", "firm.example.org"),
            (None, None),
        )

    @patch("enrich_sites.find_structured_contact", side_effect=ImportError())
    def test_fallback_retains_existing_website_matching(self, mock_contact):
        result = find_page_email(
            '<a href="mailto:hello@firm.example.org">Contact</a>',
            "https://firm.example.org/", "firm.example.org",
        )
        self.assertEqual(result, ("hello@firm.example.org", "public_website"))

    def test_structured_method_refuses_other_business_page(self):
        page = """<script type="application/ld+json">
            {"@context":"https://schema.org","@type":"Organization",
             "email":"info@wrong.example.org"}
            </script>"""
        self.assertEqual(
            find_structured_contact(page, "https://wrong.example.org/contact", "firm.example.org"),
            (None, None),
        )


if __name__ == "__main__":
    unittest.main()
