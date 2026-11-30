"""Offline checks for the source page retained by the existing email finder."""
import unittest
from unittest.mock import patch

from enrich_sites import check, main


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

    def test_finder_logs_research_outcomes_separately_and_preserves_combined_totals(self):
        responses = (
            ({'found': 1, 'none': 1, 'suppressed': 1, 'email': 'private-contact@example.org'},
             'research contacts saved: found=1 none=1 suppressed=1'),
            ({'found': True, 'none': -1, 'suppressed': 'private-value'},
             'research contacts saved: found=unknown none=unknown suppressed=unknown'),
            (None, None),
        )
        for research, expected in responses:
            with self.subTest(research=research):
                response = {'ok': True, 'found': 2}
                if research is not None:
                    response['research'] = research
                sites = [{'id': str(index), 'website': 'https://example.org'} for index in range(4)]
                with patch('sys.argv', ['enrich_sites.py', '--minutes', '1', '--workers', '1', '--pause', '0']), \
                        patch.dict('os.environ', {'WEBHOOK_SECRET': 'local-fixture', 'VERCEL_APP_URL': 'https://example.org'}), \
                        patch('enrich_sites.call', side_effect=[{'sites': sites}, response, {'sites': []}]) as caller, \
                        patch('enrich_sites.check', side_effect=lambda site, _pause: {'id': site['id'], 'email': None}), \
                        patch('enrich_sites.log') as logger:
                    self.assertEqual(main(), 0)
                messages = [call.args[0] for call in logger.call_args_list]
                self.assertEqual(caller.call_count, 3)
                self.assertIn('done: 4 websites checked, 2 new emails', messages)
                summaries = [line for line in messages if line.startswith('research contacts saved:')]
                self.assertEqual(summaries, [] if expected is None else [expected])
                self.assertNotIn('private-', '\n'.join(messages))

    def test_empty_historical_page_does_not_abandon_pending_restaurant_work(self):
        replies = [
            {'ok': True, 'sites': [], 'research_available': True, 'research_pending': True},
            {'ok': True, 'sites': [{'id': 'research:queued', 'website': 'https://bistro.fr'}], 'research_pending': True},
            {'ok': True, 'found': 1, 'research': {'found': 1, 'none': 0, 'suppressed': 0}},
            {'ok': True, 'sites': [], 'research_pending': False},
        ]
        with patch('sys.argv', ['enrich_sites.py', '--minutes', '1', '--workers', '1']), \
                patch.dict('os.environ', {'WEBHOOK_SECRET': 'local-fixture'}), \
                patch('enrich_sites.call', side_effect=replies) as caller, \
                patch('enrich_sites.check', return_value={'id': 'research:queued', 'email': 'hello@bistro.fr'}), \
                patch('enrich_sites.time.sleep') as sleep, patch('enrich_sites.log') as logger:
            self.assertEqual(main(), 0)
        self.assertEqual(caller.call_count, 4)
        sleep.assert_called_once()
        self.assertIn('done: 1 websites checked, 1 new emails', [call.args[0] for call in logger.call_args_list])

    def test_pending_scan_stops_at_the_existing_execution_budget(self):
        clock = [0, 0, 0, 61, 61]
        with patch('sys.argv', ['enrich_sites.py', '--minutes', '1']), \
                patch.dict('os.environ', {'WEBHOOK_SECRET': 'local-fixture'}), \
                patch('enrich_sites.call', return_value={'ok': True, 'sites': [], 'research_pending': True}) as caller, \
                patch('enrich_sites.time.time', side_effect=clock), \
                patch('enrich_sites.time.sleep'), patch('enrich_sites.log'):
            self.assertEqual(main(), 0)
        self.assertEqual(caller.call_count, 1)

    def test_unavailable_research_storage_is_not_reported_as_a_drained_queue(self):
        with patch('sys.argv', ['enrich_sites.py', '--minutes', '1']), \
                patch.dict('os.environ', {'WEBHOOK_SECRET': 'local-fixture'}), \
                patch('enrich_sites.call', return_value={'ok': True, 'sites': [], 'research_available': False}), \
                patch('enrich_sites.log') as logger:
            self.assertEqual(main(), 1)
        self.assertNotIn('no websites left to check', [call.args[0] for call in logger.call_args_list])

    def test_future_backoff_stops_the_current_chain_without_losing_retained_work(self):
        for deferred, label in [(3, '3 '), (True, '')]:
            with self.subTest(deferred=deferred), patch('sys.argv', ['enrich_sites.py', '--minutes', '1']), \
                    patch.dict('os.environ', {'WEBHOOK_SECRET': 'local-fixture'}), \
                    patch('enrich_sites.call', return_value={'ok': True, 'sites': [], 'research_pending': False,
                                                            'research_deferred': deferred}) as caller, \
                    patch('enrich_sites.time.sleep') as sleep, patch('enrich_sites.log') as logger:
                self.assertEqual(main(), 0)
            self.assertEqual(caller.call_count, 1)
            sleep.assert_not_called()
            self.assertIn('no websites left to check now; ' + label + 'research backlog items retained for retry',
                          [call.args[0] for call in logger.call_args_list])

    def test_partial_backlog_failure_processes_returned_sites_but_preserves_failure_status(self):
        replies = [
            {'ok': True, 'sites': [{'id': 'research:queued', 'website': 'https://bistro.fr'}],
             'research_available': False, 'research_backlog': {'scanned': 100, 'promoted': 1, 'failed': 1,
                                                             'pending': True, 'email': 'private@example.org'}},
            {'ok': True, 'found': 1},
        ]
        with patch('sys.argv', ['enrich_sites.py', '--minutes', '1', '--workers', '1']), \
                patch.dict('os.environ', {'WEBHOOK_SECRET': 'local-fixture'}), \
                patch('enrich_sites.call', side_effect=replies) as caller, \
                patch('enrich_sites.check', return_value={'id': 'research:queued', 'email': 'hello@bistro.fr'}), \
                patch('enrich_sites.log') as logger:
            self.assertEqual(main(), 1)
        self.assertEqual(caller.call_count, 2)
        messages = '\n'.join(call.args[0] for call in logger.call_args_list)
        self.assertIn('research backlog: scanned=100 promoted=1 failed=1 pending=true', messages)
        self.assertNotIn('private@example.org', messages)


if __name__ == '__main__':
    unittest.main()
