import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

from enrich_sites import check, find_page_email, get_site_batch, local_contact_pages
from site_structured_contacts import find_structured_contact
from site_social_profiles import business_social_profiles
from oss_crawler import SameSiteWebsiteRedirects


@patch("enrich_sites.log")
@patch("enrich_sites.time.time", return_value=100)
@patch("enrich_sites.time.sleep")
@patch("enrich_sites.call")
class WebsiteQueueRetryTests(unittest.TestCase):
    def test_retries_gateway_timeout_once(self, request, sleep, clock, log):
        failure = HTTPError("https://example.org/api/agency/sites", 504, "Gateway timeout", None, None)
        request.side_effect = [failure, {"sites": []}]
        self.assertEqual(get_site_batch("https://example.org", "test-secret", 100, 300), {"sites": []})
        self.assertEqual(request.call_count, 2)
        self.assertTrue(all(attempt.args[2] == "GET" for attempt in request.call_args_list))
        sleep.assert_called_once_with(5)

    def test_stops_after_second_gateway_timeout(self, request, sleep, clock, log):
        request.side_effect = HTTPError("https://example.org/api/agency/sites", 504, "Gateway timeout", None, None)
        with self.assertRaises(HTTPError):
            get_site_batch("https://example.org", "test-secret", 100, 300)
        self.assertEqual(request.call_count, 2)

    def test_skips_retry_for_authorization_or_insufficient_budget(self, request, sleep, clock, log):
        for code, deadline in ((401, 300), (504, 190)):
            with self.subTest(code=code, deadline=deadline):
                request.reset_mock()
                request.side_effect = HTTPError("https://example.org/api/agency/sites", code, "Request failed", None, None)
                with self.assertRaises(HTTPError):
                    get_site_batch("https://example.org", "test-secret", 100, deadline)
                request.assert_called_once()
        sleep.assert_not_called()


class WebsiteFinderTests(unittest.TestCase):
    def test_local_contact_links_include_non_english_navigation(self):
        page = """<a href="/es/ayuda" aria-label="Reach our office"><span>Contáctanos</span></a>
        <a href="/de/kontakt/index.html">Mail</a>
        <a href="/ar/office" aria-label="اتصل بنا"><span>✉</span></a>
        <a href="/ja/お問い合わせ">Mail</a>
        <a href="/de/kontakt/index.html#open">Kontakt</a>"""
        self.assertEqual(local_contact_pages(page, "https://firm.example.org/"), [
            "https://firm.example.org/es/ayuda",
            "https://firm.example.org/de/kontakt/index.html",
            "https://firm.example.org/ar/office",
            "https://firm.example.org/ja/%E3%81%8A%E5%95%8F%E3%81%84%E5%90%88%E3%82%8F%E3%81%9B",
        ])

    def test_contact_links_refuse_unrelated_hosts_and_non_web_links(self):
        page = """<a href="//other.example.org/kontakt">Kontakt</a>
        <a href="https://firm.example.org:444/kontakt">Kontakt</a>
        <a href="https://user@firm.example.org/kontakt">Kontakt</a>
        <a href="tel:+123">Contacto</a><a href="#contact">Contact</a>
        <a href="https://www.firm.example.org/contato">Fale conosco</a>"""
        self.assertEqual(
            local_contact_pages(page, "https://firm.example.org/"),
            ["https://www.firm.example.org/contato"],
        )

    def test_malformed_markup_keeps_prior_links_and_preserves_english_phrases(self):
        page = '<a href="/reach-us">How to contact our dentists</a><![bad]>'
        self.assertEqual(local_contact_pages(page, "https://firm.example.org/"),
                         ["https://firm.example.org/reach-us"])

    @patch("enrich_sites.fetch")
    def test_check_records_the_published_address_and_local_source_url(self, mock_fetch):
        website = "https://firm.example.org/"
        contact_url = website + "pt/contato"
        mock_fetch.side_effect = [
            '<a href="/pt/contato"><span>Fale conosco</span></a>',
            '<a href="mailto:office@firm.example.org">Office</a>',
        ]
        result = check({"id": "firm", "website": website}, 0)
        self.assertEqual(result["email"], "office@firm.example.org")
        self.assertEqual(result["signals"]["email_source_url"], contact_url)
        self.assertEqual([call.args[0] for call in mock_fetch.call_args_list], [website, contact_url])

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

    def test_rdfa_contact_point_identifies_business_mailbox(self):
        page = """<main vocab="https://schema.org/" typeof="HVACBusiness">
          <div property="contactPoint" typeof="ContactPoint">
            <a property="email" href="mailto:office%40hvac.example.org">Main office</a>
          </div>
        </main>"""
        self.assertEqual(
            find_page_email(page, "https://hvac.example.org/contact", "hvac.example.org"),
            ("office@hvac.example.org", "schema_org_rdfa"),
        )

    def test_rdfa_direct_address_and_no_individual_or_unrelated_host(self):
        page = """<div vocab="http://schema.org/">
          <div typeof="Person"><span property="email">office@hvac.example.org</span></div>
          <div typeof="HVACBusiness"><span property="email">info@wrong.example.org</span></div>
          <div typeof="Plumber"><span property="email">sales@hvac.example.org</span></div>
        </div>"""
        self.assertEqual(
            find_structured_contact(page, "https://hvac.example.org/", "hvac.example.org"),
            ("sales@hvac.example.org", "rdfa"),
        )
        self.assertEqual(
            find_structured_contact(page, "https://wrong.example.org/", "hvac.example.org"),
            (None, None),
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



class BusinessSocialProfilesTests(unittest.TestCase):
    @staticmethod
    def page(nodes):
        return '<script type="application/ld+json">' + json.dumps({
            "@context": "https://schema.org",
            "@graph": nodes,
        }) + '</script>'

    def test_extracts_only_the_site_organizations_channels_with_page_evidence(self):
        site = "https://www.dental.example.org/contact"
        html = self.page([
            {"@type": "Person", "url": site, "sameAs": "https://www.instagram.com/person"},
            {"@type": "Organization", "url": "https://thirdparty.example.org/", "sameAs": "https://www.instagram.com/thirdparty"},
            {"@type": "Dentist", "@id": "#clinic", "sameAs": [
                "https://www.facebook.com/DentalClinic/?tracking=1",
                {"@id": "https://instagram.com/Dental_Clinic"},
                "https://www.linkedin.com/in/doctor",
                "https://www.linkedin.com/company/Dental-Clinic/#about",
                "https://www.youtube.com/channel/UCA123456789012345678901",
                "https://www.instagram.com/second",
            ]},
        ])
        self.assertEqual(business_social_profiles(html, site), [
            {"platform": "facebook", "url": "https://www.facebook.com/dentalclinic", "source_url": site},
            {"platform": "instagram", "url": "https://www.instagram.com/dental_clinic", "source_url": site},
            {"platform": "linkedin", "url": "https://www.linkedin.com/company/dental-clinic", "source_url": site},
            {"platform": "youtube", "url": "https://www.youtube.com/channel/UCA123456789012345678901", "source_url": site},
        ])

    def test_refuses_shares_posts_and_unrelated_links(self):
        site = "https://dental.example.org/"
        html = self.page([{"@type": "Corporation", "url": site, "sameAs": [
            "https://www.facebook.com/sharer",
            "https://www.facebook.com/profile.php?id=1",
            "https://www.facebook.com@lookalike.example.org/dental",
            "https://www.instagram.com/p/x",
            "https://www.linkedin.com/company/dental/jobs",
            "https://www.youtube.com/watch?v=dental",
        ]}])
        html += '<a href="https://www.instagram.com/person">Staff</a>'
        self.assertEqual(business_social_profiles(html, site), [])
        self.assertEqual(business_social_profiles(html, "https://www.instagram.com/dental"), [])

    def test_records_tiktok_and_reddit_community_from_business_metadata(self):
        site = "https://hotel.example.org/contact"
        html = self.page([
            {"@type": "Person", "url": site, "sameAs": "https://www.reddit.com/user/staff"},
            {"@type": "Organization", "url": "https://unrelated.example.org/", "sameAs": "https://www.tiktok.com/@unrelated"},
            {"@type": "Organization", "url": site, "sameAs": [
                "https://www.tiktok.com/@Hotel/video/123",
                "https://www.tiktok.com/@Hotel_Official?tracking=1",
                "https://www.reddit.com/r/HotelTravel/comments/42/offer",
                "https://www.reddit.com/user/staff",
                "https://old.reddit.com/r/HotelTravel/?from=website",
            ]},
        ])
        self.assertEqual(business_social_profiles(html, site), [
            {"platform": "tiktok", "url": "https://www.tiktok.com/@hotel_official", "source_url": site},
            {"platform": "reddit", "url": "https://www.reddit.com/r/hoteltravel", "source_url": site},
        ])

    @patch("enrich_sites.fetch")
    def test_uses_only_existing_website_requests_and_adds_evidence_without_email(self, mock_fetch):
        site = "https://dental.example.org/"
        mock_fetch.side_effect = [
            self.page([{"@type": "Organization", "url": site, "sameAs": "https://www.youtube.com/@DentalClinic"}]),
            "", "", "", "",
        ]
        result = check({"id": "research:booking", "website": site}, 0)
        self.assertEqual(result["email"], None)
        self.assertEqual(result["signals"]["social_profiles"], [
            {"platform": "youtube", "url": "https://www.youtube.com/@DentalClinic", "source_url": site},
        ])
        self.assertEqual(len(mock_fetch.call_args_list), 5)
        self.assertTrue(all(urlsplit(call.args[0]).hostname == "dental.example.org" and call.kwargs["same_site"]
                            for call in mock_fetch.call_args_list))

    @patch("enrich_sites.fetch")
    def test_research_will_not_fetch_direct_social_urls(self, mock_fetch):
        for site in ("https://www.facebook.com/DentalClinic", "https://www.tiktok.com/@hotel",
                     "https://www.reddit.com/r/hoteltravel", "https://redd.it/story"):
            result = check({"id": "research:booking", "website": site}, 0)
            self.assertNotIn("social_profiles", result["signals"])
        mock_fetch.assert_not_called()

    def test_research_redirect_remains_on_website_even_if_site_links_platform(self):
        redirects = SameSiteWebsiteRedirects()
        request = Request("http://example.org/start")
        result = redirects.redirect_request(request, None, 301, "Moved", {}, "https://www.example.org/next")
        self.assertEqual(result.full_url, "https://www.example.org/next")
        self.assertIsNone(redirects.redirect_request(
            request, None, 301, "Moved", {}, "https://www.facebook.com/DentalClinic"
        ))


if __name__ == "__main__":
    unittest.main()
