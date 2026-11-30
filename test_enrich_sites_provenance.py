"""Offline checks for the source page retained by the existing email finder."""
import unittest
from unittest.mock import patch

from enrich_sites import check


class EmailSourceTests(unittest.TestCase):
    def test_homepage_source_is_retained(self):
        with patch('enrich_sites.fetch', return_value='<html>Business</html>'), \
             patch('enrich_sites.find_page_email', return_value=('hello@bistro.fr', 'public_website')), \
             patch('enrich_sites.time.sleep'):
            result = check({'id': 'research:listing', 'website': 'https://bistro.fr/'}, 0)
        self.assertEqual(result['id'], 'research:listing')
        self.assertEqual(result['signals']['email_source_url'], 'https://bistro.fr/')

    def test_contact_page_source_is_retained(self):
        with patch('enrich_sites.fetch', return_value='<html>Business</html>'), \
             patch('enrich_sites.find_page_email', side_effect=[(None, None), ('hello@bistro.fr', 'schema_org_json_ld')]), \
             patch('enrich_sites.time.sleep'):
            result = check({'id': 'research:listing', 'website': 'https://bistro.fr/'}, 0)
        self.assertEqual(result['signals']['email_source_url'], 'https://bistro.fr/contact')
        self.assertEqual(result['signals']['email_source_method'], 'schema_org_json_ld')

    def test_missing_email_does_not_invent_a_source(self):
        with patch('enrich_sites.fetch', return_value=''), patch('enrich_sites.time.sleep'):
            result = check({'id': 'research:listing', 'website': 'https://bistro.fr/'}, 0)
        self.assertIsNone(result['email'])
        self.assertNotIn('email_source_url', result['signals'])


if __name__ == '__main__':
    unittest.main()
