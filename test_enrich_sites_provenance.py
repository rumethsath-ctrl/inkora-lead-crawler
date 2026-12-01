"""Offline checks for source provenance and recoverable result persistence."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from company_enrichment import CompanyEnrichment, apollo_company, clay_company
from enrich_sites import (check, main, save_acknowledgement, PendingResults,
                          PENDING_HEADER, SaveAcknowledgementError, declared_page_language)


def legacy_id(index):
    return f'{index:08x}-0000-4000-8000-000000000000'


def research_id(index):
    return f'research:v1/FR/{index:064x}.json'


def site(identifier):
    return {'id': identifier, 'website': 'https://bistro.fr'}


class CompanyEnrichmentTests(unittest.TestCase):
    def test_optional_calls_are_bounded_and_deduplicate_company_domains(self):
        domains = ["bistro.fr", "www.bistro.fr", "cabinet.fr", "clinic.es", "bakery.de"]
        sites = [{"id": research_id(i), "website": f"https://{domain}/contact"}
                 for i, domain in enumerate(domains)]
        results = [{"signals": {"website_reachable": True}} for _ in sites]
        with patch("company_enrichment.apollo_company", return_value={"provider": "apollo"}) as apollo, \
             patch("company_enrichment.clay_company", return_value={"provider": "clay"}) as clay:
            providers = CompanyEnrichment({
                "APOLLO_API_KEY": "mock-apollo", "CLAY_PUBLIC_API_KEY": "mock-clay",
                "INKORA_CLAY_COMPANY_ROUTINE_ID": "function:t_company",
            })
            providers.enrich(sites, results)
            providers.enrich(sites, results)
        clay.assert_called_once_with("mock-clay", "function:t_company", "bistro.fr")
        self.assertEqual([call.args[1] for call in apollo.call_args_list], ["cabinet.fr", "clinic.es"])
        self.assertEqual(providers.saved, {"apollo": 2, "clay": 1})
        self.assertNotIn("company_enrichment", results[1]["signals"])
        self.assertNotIn("company_enrichment", results[4]["signals"])

    def test_apollo_keeps_company_metadata_and_requires_the_requested_domain(self):
        with patch("company_enrichment.request_json", return_value={"organization": {
                "primary_domain": "bistro.fr", "industry": "Hospitality", "languages": ["French"],
                "email": "private@bistro.fr"}}):
            self.assertIsNone(apollo_company("mock", "other.fr"))
            self.assertEqual(apollo_company("mock", "bistro.fr"), {
                "provider": "apollo", "industry": "Hospitality", "languages": ["French"],
            })

    def test_clay_does_not_start_a_paid_operation_with_insufficient_credits(self):
        with patch("company_enrichment.request_json", return_value={
                "balance": 35, "action_execution_balance": 50, "user": {"balance": 1}}) as request:
            self.assertIsNone(clay_company("mock", "function:t_company", "bistro.fr"))
            self.assertEqual(request.call_count, 1)

    def test_clay_reads_only_the_configured_company_result(self):
        replies = [
            {"balance": 35, "action_execution_balance": 50},
            {"routine_run_id": "run_company"},
            {"status": "running"},
            {"status": "complete", "data": [{"id": "company", "status": "complete",
                                            "result": {"industry": "Hospitality", "phone": "123"}}]},
        ]
        with patch("company_enrichment.request_json", side_effect=replies) as request, \
             patch("company_enrichment.time.sleep"):
            result = clay_company("mock", "function:t_company", "bistro.fr")
        self.assertEqual(result, {"provider": "clay", "industry": "Hospitality"})
        self.assertEqual(request.call_args_list[1].args[-1], {
            "items": [{"id": "company", "inputs": {"domain": "bistro.fr"}}],
        })


class IsolatedPendingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.pending_path = Path(temporary.name) / 'pending.enc'
        environment = patch.dict('os.environ', {'INKORA_PENDING_RESULTS': str(self.pending_path)})
        environment.start()
        self.addCleanup(environment.stop)


class EmailSourceTests(IsolatedPendingTest):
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

    def test_website_language_prefers_the_localized_email_source(self):
        pages = ['<html lang="en-US"><a href="/fr/assistance">Nous joindre</a></html>',
                 '<html lang="fr-CA"><a href="mailto:contact@bistro.fr">Bonjour</a></html>']
        with patch('enrich_sites.fetch', side_effect=pages) as fetch, patch('enrich_sites.time.sleep'):
            result = check(site(research_id(1)), 0)
        self.assertEqual(result['email'], 'contact@bistro.fr')
        self.assertEqual(result['signals']['website_language'], 'fr')
        self.assertEqual(result['signals']['email_source_url'], 'https://bistro.fr/fr/assistance')
        self.assertEqual(fetch.call_args_list[1].args[0], 'https://bistro.fr/fr/assistance')

    def test_website_language_uses_the_declared_homepage_as_fallback(self):
        pages = ['<html lang="ar-AE"><a href="/support">اتصل بنا</a></html>',
                 '<html><a href="mailto:contact@bistro.fr">Contact</a></html>']
        with patch('enrich_sites.fetch', side_effect=pages), patch('enrich_sites.time.sleep'):
            result = check(site(research_id(1)), 0)
        self.assertEqual(result['signals']['website_language'], 'ar')

    def test_website_language_without_a_declaration_is_unknown(self):
        page = '<html><p lang="fr">Contact</p><a href="mailto:contact@bistro.fr">Bonjour</a></html>'
        with patch('enrich_sites.fetch', return_value=page), patch('enrich_sites.time.sleep'):
            result = check(site(research_id(1)), 0)
        self.assertEqual(result['email'], 'contact@bistro.fr')
        self.assertNotIn('website_language', result['signals'])

    def test_invalid_and_ambiguous_root_languages_are_ignored(self):
        for declared in ('und', 'mul', 'zxx', 'fr--CA', 'French', 'fr_CA'):
            with self.subTest(declared=declared):
                self.assertIsNone(declared_page_language(f'<html lang="{declared}"></html>'))
        self.assertEqual(declared_page_language('<!-- <html lang="en"> --><HTML lang=" ZH-hant-TW ">'), 'zh')
        self.assertEqual(declared_page_language('<html xml:lang="fil-PH">'), 'fil')

    def test_missing_email_does_not_invent_a_source(self):
        with patch('enrich_sites.fetch', return_value=''), patch('enrich_sites.time.sleep'):
            result = check({'id': 'research:listing', 'website': 'https://bistro.fr/'}, 0)
        self.assertIsNone(result['email'])
        self.assertNotIn('email_source_url', result['signals'])

    def test_finder_logs_research_outcomes_separately_and_preserves_combined_totals(self):
        # Top-level found already includes the research count. The legacy none/
        # duplicate fields do not include research outcomes.
        response = {'ok': True, 'found': 2, 'none': 0, 'duplicate': 0,
                    'research': {'found': 1, 'none': 1, 'suppressed': 1,
                                 'email': 'private-contact@example.org'}}
        sites = [site(research_id(i)) for i in range(3)] + [site(legacy_id(1))]
        with patch('sys.argv', ['enrich_sites.py', '--minutes', '1', '--workers', '1', '--pause', '0']), \
                patch.dict('os.environ', {'WEBHOOK_SECRET': 'local-fixture', 'VERCEL_APP_URL': 'https://example.org'}), \
                patch('enrich_sites.call', side_effect=[{'ok': True, 'sites': sites}, response, {'ok': True, 'sites': []}]) as caller, \
                patch('enrich_sites.check', side_effect=lambda row, _pause: {'id': row['id'], 'email': None}), \
                patch('enrich_sites.log') as logger:
            self.assertEqual(main(), 0)
        messages = [call.args[0] for call in logger.call_args_list]
        self.assertEqual(caller.call_count, 3)
        self.assertIn('done: 4 websites checked, 2 new emails', messages)
        self.assertIn('research contacts saved: found=1 none=1 suppressed=1', messages)
        self.assertNotIn('private-', '\n'.join(messages))

    def test_empty_historical_page_does_not_abandon_pending_restaurant_work(self):
        replies = [
            {'ok': True, 'sites': [], 'research_available': True, 'research_pending': True},
            {'ok': True, 'sites': [site(research_id(1))], 'research_pending': True},
            {'ok': True, 'found': 1, 'research': {'found': 1, 'none': 0, 'suppressed': 0}},
            {'ok': True, 'sites': [], 'research_pending': False},
        ]
        with patch('sys.argv', ['enrich_sites.py', '--minutes', '1', '--workers', '1']), \
                patch.dict('os.environ', {'WEBHOOK_SECRET': 'local-fixture'}), \
                patch('enrich_sites.call', side_effect=replies) as caller, \
                patch('enrich_sites.check', return_value={'id': research_id(1), 'email': 'hello@bistro.fr'}), \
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
            {'ok': True, 'sites': [site(research_id(1))],
             'research_available': False, 'research_backlog': {'scanned': 100, 'promoted': 1, 'failed': 1,
                                                             'pending': True, 'email': 'private@example.org'}},
            {'ok': True, 'found': 1, 'research': {'found': 1, 'none': 0, 'suppressed': 0}},
        ]
        with patch('sys.argv', ['enrich_sites.py', '--minutes', '1', '--workers', '1']), \
                patch.dict('os.environ', {'WEBHOOK_SECRET': 'local-fixture'}), \
                patch('enrich_sites.call', side_effect=replies) as caller, \
                patch('enrich_sites.check', return_value={'id': research_id(1), 'email': 'hello@bistro.fr'}), \
                patch('enrich_sites.log') as logger:
            self.assertEqual(main(), 1)
        self.assertEqual(caller.call_count, 2)
        messages = '\n'.join(call.args[0] for call in logger.call_args_list)
        self.assertIn('research backlog: scanned=100 promoted=1 failed=1 pending=true', messages)
        self.assertNotIn('private@example.org', messages)


class SaveAcknowledgementTests(IsolatedPendingTest):
    def run_finder(self, sites, responses):
        # Each subtest is an independent job, not a recovery of its predecessor.
        self.pending_path.unlink(missing_ok=True)
        with patch('sys.argv', ['enrich_sites.py', '--minutes', '1', '--workers', '1', '--pause', '0']), \
                patch.dict('os.environ', {'WEBHOOK_SECRET': 'private-secret-fixture'}), \
                patch('enrich_sites.call', side_effect=[{'ok': True, 'sites': sites}, *responses]) as caller, \
                patch('enrich_sites.check', side_effect=lambda row, _pause: {'id': row['id'], 'email': None}), \
                patch('enrich_sites.log') as logger:
            result = main()
        return result, caller.call_args_list, [c.args[0] for c in logger.call_args_list]

    def assert_incomplete(self, response):
        result, calls, messages = self.run_finder([site(research_id(1))], [response])
        self.assertEqual(result, 1)
        self.assertEqual([c.args[2] for c in calls], ['GET', 'POST'])
        self.assertTrue(any('result persistence incomplete' in line for line in messages))
        self.assertFalse(any(line.startswith(('done:', 'checked ', 'research contacts saved:')) for line in messages))
        self.assertNotIn('private-', '\n'.join(messages))

    def test_http_failure_stops_without_post_retry_or_another_claim(self):
        self.assert_incomplete(HTTPError('https://example.org', 503, 'private-error-body', None, None))

    def test_uncertain_timeout_stops_without_resubmitting_a_possibly_saved_batch(self):
        self.assert_incomplete(TimeoutError('private-response-body'))

    def test_http200_error_or_malformed_response_never_counts_as_saved(self):
        for response in [None, [], {}, {'ok': False, 'error': 'private-error-body'},
                         {'ok': True, 'found': True}, {'ok': True, 'found': '1'},
                         {'ok': True, 'found': -1}, {'ok': True, 'found': 2},
                         {'ok': True, 'found': 1},
                         {'ok': True, 'found': 1, 'research': {'found': 1, 'none': 0, 'suppressed': True}}]:
            with self.subTest(response=response):
                self.assert_incomplete(response)

    def test_partial_research_ack_is_uncertain_even_when_it_may_be_a_completed_replay(self):
        # Older servers do not count completed idempotent replays. A short
        # response cannot certify this batch; retain the journal and stop.
        self.assert_incomplete({'ok': True, 'found': 0, 'none': 0, 'duplicate': 0,
                                'research': {'found': 0, 'none': 0, 'suppressed': 0}})

    def test_complete_research_replay_ack_counts_unique_completed_results(self):
        found, research = save_acknowledgement([site(research_id(1)), site(research_id(2))], {
            'ok': True, 'found': 1, 'none': 0, 'duplicate': 0,
            'research': {'found': 1, 'none': 0, 'suppressed': 0, 'processed': 2, 'already_saved': 1}})
        self.assertEqual(found, 1)
        self.assertEqual(research['processed'], 2)
        self.assertEqual(research['already_saved'], 1)

    def test_invalid_research_replay_counts_are_not_treated_as_complete(self):
        research_responses = [
            {'found': 0, 'none': 0, 'suppressed': 0, 'processed': 1, 'already_saved': 0},
            {'found': 0, 'none': 0, 'suppressed': 0, 'processed': 0, 'already_saved': 1},
            {'found': 1, 'none': 0, 'suppressed': 0, 'processed': 1, 'already_saved': 1},
            {'found': 0, 'none': 0, 'suppressed': 0, 'processed': 1},
            {'found': 0, 'none': 0, 'suppressed': 0, 'already_saved': 1},
            {'found': 0, 'none': 0, 'suppressed': 0, 'processed': True, 'already_saved': 1},
        ]
        for research in research_responses:
            with self.subTest(research=research):
                self.assert_incomplete({'ok': True, 'found': research['found'], 'research': research})

    def test_legacy_partial_or_inconsistent_ack_is_rejected(self):
        responses = [
            {'ok': True, 'found': 0, 'none': 0, 'duplicate': 0},
            {'ok': True, 'found': 1, 'none': 1, 'duplicate': 0},
            {'ok': True, 'found': 1, 'none': 0},
            {'ok': True, 'found': 0, 'none': 1, 'duplicate': 0,
             'research': {'found': 1, 'none': 0, 'suppressed': 0}},
        ]
        for response in responses:
            with self.subTest(response=response):
                result, calls, messages = self.run_finder([site(legacy_id(1))], [response])
                self.assertEqual(result, 1)
                self.assertEqual(len(calls), 2)
                self.assertFalse(any(line.startswith('done:') for line in messages))

    def test_full_legacy_ack_accepts_no_email_and_duplicate_outcomes(self):
        rows = [site(legacy_id(i)) for i in range(3)]
        result, calls, messages = self.run_finder(rows, [
            {'ok': True, 'found': 1, 'none': 1, 'duplicate': 1}, {'ok': True, 'sites': []}])
        self.assertEqual(result, 0)
        self.assertEqual(len(calls), 3)
        self.assertIn('done: 3 websites checked, 1 new emails', messages)

    def test_mixed_namespace_ack_does_not_add_research_found_twice(self):
        rows = [site(legacy_id(1)), site(research_id(1))]
        found, research = save_acknowledgement(rows, {
            'ok': True, 'found': 2, 'none': 0, 'duplicate': 0,
            'research': {'found': 1, 'none': 0, 'suppressed': 0}})
        self.assertEqual(found, 2)
        self.assertEqual(research['found'], 1)

    def test_research_found_cannot_exceed_combined_found(self):
        with self.assertRaises(SaveAcknowledgementError):
            save_acknowledgement([site(research_id(1))], {
                'ok': True, 'found': 0, 'none': 0, 'duplicate': 0,
                'research': {'found': 1, 'none': 0, 'suppressed': 0}})

    def test_later_batch_failure_keeps_only_previously_confirmed_counts(self):
        rows = [site(legacy_id(i)) for i in range(401)]
        result, calls, messages = self.run_finder(rows, [
            {'ok': True, 'found': 200, 'none': 0, 'duplicate': 0},
            HTTPError('https://example.org', 502, 'private-body', None, None)])
        self.assertEqual(result, 1)
        self.assertEqual([c.args[2] for c in calls], ['GET', 'POST', 'POST'])
        self.assertTrue(any('200 websites confirmed before this batch, 200 results unconfirmed, 1 not submitted' in m for m in messages))
        self.assertFalse(any(line.startswith('done:') for line in messages))

    def test_unsupported_duplicate_or_oversize_research_ids_are_not_submitted(self):
        batches = [[site('research:invalid')], [site(legacy_id(1)), site(legacy_id(1))],
                   [site(research_id(i)) for i in range(51)]]
        for rows in batches:
            with self.subTest(size=len(rows)):
                result, calls, _ = self.run_finder(rows, [])
                self.assertEqual(result, 1)
                self.assertEqual([c.args[2] for c in calls], ['GET'])


class PendingResultsTests(IsolatedPendingTest):
    app = 'https://example.org'
    secret = 'private-secret-fixture'

    def setUp(self):
        super().setUp()
        self.journal = PendingResults(self.pending_path, self.secret, self.app)

    @staticmethod
    def result(row):
        return {'id': row['id'], 'email': 'hello@bistro.fr', 'score': 65,
                'signals': {'email_source_url': 'https://bistro.fr/contact',
                            'email_source_method': 'public_website',
                            'social_profiles': ['https://www.instagram.com/bistro/']}}

    def run_finder(self, responses, secret=None, app=None, check_effect=None):
        with patch('sys.argv', ['enrich_sites.py', '--minutes', '1', '--workers', '1', '--pause', '0']), \
                patch.dict('os.environ', {'WEBHOOK_SECRET': secret or self.secret,
                                         'VERCEL_APP_URL': app or self.app}), \
                patch('enrich_sites.call', side_effect=responses) as caller, \
                patch('enrich_sites.check', side_effect=check_effect or (lambda row, _pause: self.result(row))) as checker, \
                patch('enrich_sites.log') as logger:
            code = main()
        return code, caller, checker, [c.args[0] for c in logger.call_args_list]

    def test_failed_post_is_durable_and_next_job_replays_without_get_or_recrawl(self):
        rows = [site(research_id(1)), site(legacy_id(1))]
        expected = [self.result(row) for row in rows]

        def fail_after_journal(app, secret, method, body=None, **kwargs):
            if method == 'GET':
                return {'ok': True, 'sites': rows}
            # Results, including provenance, must be durable before the request.
            self.assertEqual(self.journal.read(), {'phase': 'results', 'items': expected})
            raise TimeoutError('private-response-body')

        code, caller, checker, messages = self.run_finder(fail_after_journal)
        self.assertEqual(code, 1)
        self.assertEqual([c.args[2] for c in caller.call_args_list], ['GET', 'POST'])
        self.assertEqual(checker.call_count, 2)
        self.assertEqual(self.journal.read(), {'phase': 'results', 'items': expected})
        encrypted = self.pending_path.read_bytes()
        for private in (b'hello@bistro.fr', self.secret.encode(), b'https://bistro.fr/contact', b'instagram'):
            self.assertNotIn(private, encrypted)
        self.assertNotIn('private-', '\n'.join(messages))

        # The prior POST may already have committed. Both legacy duplicates and
        # completed immutable research results are acknowledged by this replay.
        replay_ack = {'ok': True, 'found': 0, 'none': 0, 'duplicate': 1,
                      'research': {'found': 0, 'none': 0, 'suppressed': 0,
                                   'processed': 1, 'already_saved': 1}}
        code, caller, checker, messages = self.run_finder([replay_ack])
        self.assertEqual(code, 0)
        self.assertEqual([c.args[2] for c in caller.call_args_list], ['POST'])
        self.assertEqual(caller.call_args.args[3]['items'], expected)
        checker.assert_not_called()
        self.assertEqual(self.journal.read(), {'phase': 'results', 'items': []})
        self.assertTrue(self.pending_path.is_file())
        self.assertNotEqual(self.pending_path.read_bytes(), encrypted)
        self.assertTrue(any(m.startswith('recovered: 2 website results acknowledged') for m in messages))

        # Empty state persists as a cache tombstone; the following run can claim
        # new work without falling back to the earlier non-empty state.
        code, caller, checker, _ = self.run_finder([{'ok': True, 'sites': []}])
        self.assertEqual(code, 0)
        self.assertEqual([c.args[2] for c in caller.call_args_list], ['GET'])
        checker.assert_not_called()

    def test_partial_or_malformed_ack_preserves_exact_encrypted_pending_batch(self):
        pending = [self.result(site(research_id(1)))]
        for response in [None, {'ok': False}, {'ok': True, 'found': 0,
                        'research': {'found': 0, 'none': 0, 'suppressed': 0,
                                     'processed': 0, 'already_saved': 0}}]:
            with self.subTest(response=response):
                self.journal.write(pending)
                encrypted = self.pending_path.read_bytes()
                code, caller, checker, _ = self.run_finder([response])
                self.assertEqual(code, 1)
                self.assertEqual([c.args[2] for c in caller.call_args_list], ['POST'])
                checker.assert_not_called()
                self.assertEqual(self.pending_path.read_bytes(), encrypted)
                self.assertEqual(self.journal.read(), {'phase': 'results', 'items': pending})

    def test_later_failure_preserves_unconfirmed_and_not_yet_submitted_parts(self):
        rows = [site(legacy_id(i)) for i in range(401)]
        code, caller, _, messages = self.run_finder([
            {'ok': True, 'sites': rows},
            {'ok': True, 'found': 200, 'none': 0, 'duplicate': 0},
            HTTPError(self.app, 503, 'private-response-body', None, None),
        ])
        self.assertEqual(code, 1)
        self.assertEqual([c.args[2] for c in caller.call_args_list], ['GET', 'POST', 'POST'])
        self.assertEqual(self.journal.read(), {'phase': 'results', 'items': [self.result(row) for row in rows[200:]]})
        self.assertTrue(any('200 websites confirmed before this batch, 200 results unconfirmed, 1 not submitted' in m for m in messages))
        self.assertFalse(any(m.startswith('done:') for m in messages))

    def test_secret_rotation_wrong_app_and_modified_ciphertext_fail_before_network(self):
        pending = [self.result(site(legacy_id(1)))]
        for scenario in ('secret', 'app', 'tamper'):
            with self.subTest(scenario=scenario):
                self.journal.write(pending)
                if scenario == 'tamper':
                    modified = bytearray(self.pending_path.read_bytes())
                    modified[-1] ^= 1
                    self.pending_path.write_bytes(modified)
                encrypted = self.pending_path.read_bytes()
                code, caller, checker, messages = self.run_finder([],
                    secret='private-rotated-secret' if scenario == 'secret' else None,
                    app='https://different.example.org' if scenario == 'app' else None)
                self.assertEqual(code, 1)
                caller.assert_not_called()
                checker.assert_not_called()
                self.assertEqual(self.pending_path.read_bytes(), encrypted)
                self.assertTrue(any('cannot be authenticated' in m for m in messages))
                self.assertNotIn('private-', '\n'.join(messages))
                self.assertNotIn('hello@bistro.fr', '\n'.join(messages))

    def test_plaintext_or_invalid_journal_is_not_silently_reset(self):
        for invalid in (b'{"items":[{"email":"private-contact@example.org"}]}', b''):
            with self.subTest(size=len(invalid)):
                self.pending_path.write_bytes(invalid)
                code, caller, checker, messages = self.run_finder([])
                self.assertEqual(code, 1)
                caller.assert_not_called()
                checker.assert_not_called()
                self.assertEqual(self.pending_path.read_bytes(), invalid)
                self.assertNotIn('private-contact', '\n'.join(messages))

    def test_failed_issued_site_checkpoint_blocks_crawling_and_the_first_post(self):
        self.journal.write([])
        encrypted = self.pending_path.read_bytes()
        with patch('enrich_sites.PendingResults.write', side_effect=OSError('private-disk-detail')):
            code, caller, checker, messages = self.run_finder([{'ok': True, 'sites': [site(legacy_id(1))]}])
        self.assertEqual(code, 1)
        self.assertEqual([c.args[2] for c in caller.call_args_list], ['GET'])
        checker.assert_not_called()
        self.assertEqual(self.pending_path.read_bytes(), encrypted)
        self.assertNotIn('private-', '\n'.join(messages))

    def test_failed_journal_advance_after_ack_preserves_results_for_idempotent_replay(self):
        pending = [self.result(site(legacy_id(1)))]
        self.journal.write(pending)
        encrypted = self.pending_path.read_bytes()
        with patch('enrich_sites.PendingResults.write', side_effect=OSError('private-disk-detail')):
            code, caller, checker, messages = self.run_finder([
                {'ok': True, 'found': 1, 'none': 0, 'duplicate': 0}])
        self.assertEqual(code, 1)
        self.assertEqual([c.args[2] for c in caller.call_args_list], ['POST'])
        checker.assert_not_called()
        self.assertEqual(self.pending_path.read_bytes(), encrypted)
        self.assertFalse(any(m.startswith('recovered:') for m in messages))
        self.assertNotIn('private-', '\n'.join(messages))

    def test_atomic_replace_failure_keeps_previous_state_and_removes_temporary_ciphertext(self):
        pending = [self.result(site(legacy_id(1)))]
        self.journal.write(pending)
        encrypted = self.pending_path.read_bytes()
        with patch('enrich_sites.os.replace', side_effect=OSError('local fixture')):
            with self.assertRaises(OSError):
                self.journal.write([])
        self.assertEqual(self.pending_path.read_bytes(), encrypted)
        self.assertEqual(self.journal.read(), {'phase': 'results', 'items': pending})
        self.assertEqual(list(self.pending_path.parent.glob('.pending-*')), [])

    def test_new_state_is_explicitly_empty_and_uses_private_file_permissions(self):
        self.assertFalse(self.pending_path.exists())
        self.assertEqual(self.journal.read(), {'phase': 'results', 'items': []})
        self.assertTrue(self.pending_path.is_file())
        self.assertEqual(self.pending_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(PendingResults(self.pending_path, self.secret, self.app).read(), {'phase': 'results', 'items': []})

    def test_interrupted_crawl_recovers_issued_sites_before_any_new_queue_get(self):
        rows = [site(legacy_id(1)), site(legacy_id(2))]
        methods = []

        def queue(app, secret, method, **kwargs):
            methods.append(method)
            self.assertEqual(method, 'GET')
            return {'ok': True, 'sites': rows}

        def interrupted_check(row, pause):
            # A runner killed while checking public pages leaves the originally
            # claimed IDs and URLs in the encrypted cache for the next job.
            self.assertEqual(self.journal.read(), {'phase': 'sites', 'items': rows})
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_finder(queue, check_effect=interrupted_check)
        self.assertEqual(methods, ['GET'])
        self.assertEqual(self.journal.read(), {'phase': 'sites', 'items': rows})
        self.assertNotIn(b'https://bistro.fr', self.pending_path.read_bytes())

        def acknowledge(app, secret, method, body):
            self.assertEqual(method, 'POST')
            expected = [self.result(row) for row in rows]
            self.assertEqual(self.journal.read(), {'phase': 'results', 'items': expected})
            self.assertEqual(body['items'], expected)
            return {'ok': True, 'found': 2, 'none': 0, 'duplicate': 0}

        code, caller, checker, messages = self.run_finder(acknowledge)
        self.assertEqual(code, 0)
        self.assertEqual([c.args[2] for c in caller.call_args_list], ['POST'])
        self.assertEqual([c.args[0] for c in checker.call_args_list], rows)
        self.assertEqual(self.journal.read(), {'phase': 'results', 'items': []})
        self.assertTrue(any(m.startswith('recovering 2 issued websites') for m in messages))

    def test_failed_result_checkpoint_preserves_issued_sites_and_blocks_post(self):
        rows = [site(legacy_id(1))]
        self.journal.write(rows, phase='sites')
        encrypted = self.pending_path.read_bytes()
        with patch('enrich_sites.PendingResults.write', side_effect=OSError('private-disk-detail')):
            code, caller, checker, messages = self.run_finder([])
        self.assertEqual(code, 1)
        caller.assert_not_called()
        self.assertEqual(checker.call_count, 1)
        self.assertEqual(self.pending_path.read_bytes(), encrypted)
        self.assertEqual(self.journal.read(), {'phase': 'sites', 'items': rows})
        self.assertNotIn('private-', '\n'.join(messages))

    def encrypted_fixture(self, state):
        nonce = os.urandom(12)
        encrypted = PENDING_HEADER + nonce + self.journal.cipher.encrypt(
            nonce, json.dumps(state).encode(), self.journal.aad)
        self.pending_path.write_bytes(encrypted)

    def test_original_v1_result_payload_recovers_and_becomes_empty_current_state(self):
        pending = [self.result(site(legacy_id(1)))]
        self.encrypted_fixture({'version': 1, 'items': pending})
        self.assertEqual(self.journal.read(), {'phase': 'results', 'items': pending})
        code, caller, checker, _ = self.run_finder([
            {'ok': True, 'found': 0, 'none': 0, 'duplicate': 1}])
        self.assertEqual(code, 0)
        self.assertEqual([c.args[2] for c in caller.call_args_list], ['POST'])
        checker.assert_not_called()
        self.assertEqual(self.journal.read(), {'phase': 'results', 'items': []})

    def test_authenticated_but_invalid_state_is_retained_without_claim_or_crawl(self):
        invalid_states = [
            {'version': True, 'items': []},
            {'version': 3, 'phase': 'results', 'items': []},
            {'version': 2, 'phase': 'unknown', 'items': []},
            {'version': 2, 'phase': 'results', 'items': {}},
            {'version': 2, 'phase': 'sites', 'items': [{'id': legacy_id(1)}]},
            {'version': 2, 'phase': 'sites', 'items': [{'id': legacy_id(1), 'website': 123}]},
            {'version': 2, 'phase': 'sites', 'items': [{'id': legacy_id(1), 'website': 'x' * 8193}]},
            {'version': 2, 'phase': 'sites', 'items': [site(legacy_id(i)) for i in range(1001)]},
        ]
        for state in invalid_states:
            with self.subTest(version=state['version'], phase=state.get('phase')):
                self.encrypted_fixture(state)
                encrypted = self.pending_path.read_bytes()
                code, caller, checker, _ = self.run_finder([])
                self.assertEqual(code, 1)
                caller.assert_not_called()
                checker.assert_not_called()
                self.assertEqual(self.pending_path.read_bytes(), encrypted)


if __name__ == '__main__':
    unittest.main()
