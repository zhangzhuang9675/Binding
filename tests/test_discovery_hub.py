import tempfile
import unittest
from unittest.mock import patch

from film_share.discovery_hub import DiscoveryHub, source_fingerprint
from film_share.web_store import WebStore, WEB_SCHEMA_VERSION


SOURCES = [
    {'id': 'one', 'name': 'One', 'url': 'https://one.example/', 'kind': 'html', 'enabled': True},
    {'id': 'two', 'name': 'Two', 'url': 'https://two.example/', 'kind': 'html', 'enabled': True},
]


class HubFixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hub = DiscoveryHub(self.temp.name + '/web.sqlite3')

    def tearDown(self):
        self.temp.cleanup()


class DiscoveryHubTests(HubFixture, unittest.TestCase):

    def test_share_identity_keeps_different_access_codes_distinct(self):
        from film_share.discovery_hub import _share_identity
        self.assertNotEqual(
            _share_identity('https://pan.quark.cn/s/same?pwd=1111'),
            _share_identity('https://pan.quark.cn/s/same?pwd=2222'))

    def test_candidate_upsert_keeps_id_and_first_seen(self):
        result = {'items': [{'title': 'Example', 'url': 'https://one.example/post?id=1&utm_source=x', 'poster_url': '', 'pub_date': '', 'tags': [], 'cloud_links': [], 'cloud_type': ''}], 'page': 1, 'next_page': None, 'has_more': False}
        with patch('film_share.discovery_hub.resource_discovery.search', return_value=result):
            first = self.hub.search(SOURCES[:1], 'Example', page=1)
            second = self.hub.search(SOURCES[:1], 'Example', page=1)
        self.assertEqual(first['items'][0]['id'], second['items'][0]['id'])
        self.assertEqual(self.hub.candidates()['total'], 1)
        self.assertEqual(self.hub.candidates()['items'][0]['status'], 'new')
        self.assertEqual(self.hub.candidates()['items'][0]['candidate_key'], second['items'][0]['candidate_key'])

    def test_multi_source_failure_isolated_and_persisted_success(self):
        def search(source, keyword, *, page=1):
            if source['id'] == 'two':
                raise ValueError('connection detail must not leak')
            return {'items': [{'title': 'One', 'url': 'https://one.example/post', 'poster_url': '', 'pub_date': '', 'tags': [], 'cloud_links': [], 'cloud_type': ''}], 'page': page, 'next_page': None, 'has_more': False}
        with patch('film_share.discovery_hub.resource_discovery.search', side_effect=search):
            result = self.hub.search(SOURCES, 'One')
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['sources'][0]['status'], 'available')
        self.assertEqual(result['sources'][1]['status'], 'error')
        self.assertEqual(result['sources'][1]['error'], 'unavailable')
        self.assertEqual(self.hub.candidates()['total'], 1)

    def test_transient_source_failure_is_retried_and_reported(self):
        from film_share.resource_discovery import DiscoveryError
        result = {'items': [{'title': 'One', 'url': 'https://one.example/post',
                             'poster_url': '', 'pub_date': '', 'tags': [],
                             'cloud_links': [], 'cloud_type': ''}],
                  'page': 1, 'next_page': None, 'has_more': False}
        with patch('film_share.discovery_hub.resource_discovery.search',
                   side_effect=[DiscoveryError('temporary', code='network'), result]) as search:
            found = self.hub.search(SOURCES[:1], 'One')
        self.assertEqual(search.call_count, 2)
        self.assertEqual(len(found['items']), 1)
        self.assertEqual(found['sources'][0]['attempts'], 2)
        self.assertTrue(found['sources'][0]['retried'])

    def test_transient_source_failure_is_retried_before_being_reported(self):
        from film_share.resource_discovery import DiscoveryError
        with patch('film_share.discovery_hub.resource_discovery.search',
                   side_effect=DiscoveryError('temporary', code='timeout')) as search:
            found = self.hub.search(SOURCES[:1], 'One')
        self.assertEqual(search.call_count, 2)
        self.assertEqual(found['sources'][0]['attempts'], 2)
        self.assertTrue(found['sources'][0]['retried'])
        self.assertEqual(found['sources'][0]['error'], 'timeout')

    def test_status_and_filters_survive_reopen(self):
        item = {'title': 'Example', 'url': 'https://one.example/post', 'poster_url': '', 'pub_date': '', 'tags': ['tv'], 'cloud_links': ['https://pan.baidu.com/s/id'], 'cloud_type': 'baidu'}
        with patch('film_share.discovery_hub.resource_discovery.search', return_value={'items': [item], 'page': 1, 'next_page': None, 'has_more': False}):
            result = self.hub.search(SOURCES[:1], 'Example')
        self.hub.set_status(result['items'][0]['id'], 'ignored')
        reopened = DiscoveryHub(self.temp.name + '/web.sqlite3')
        self.assertEqual(reopened.candidates(status='ignored')['total'], 1)
        self.assertEqual(reopened.candidates(search='example')['items'][0]['status'], 'ignored')
        with self.assertRaises(ValueError):
            reopened.set_status(result['items'][0]['id'], 'registered')

    def test_health_uses_fingerprint_and_draft_does_not_overwrite(self):
        with patch('film_share.discovery_hub.resource_discovery.probe', return_value={'status': 'available'}):
            saved = self.hub.check_source(SOURCES[0], persist=True)
            draft = {**SOURCES[0], 'name': 'Changed'}
            transient = self.hub.check_source(draft, persist=True, saved_sources=SOURCES)
        self.assertEqual(saved['status'], 'available')
        self.assertEqual(transient['status'], 'available')
        health = self.hub.health(SOURCES)
        self.assertEqual(health['items'][0]['status'], 'available')
        self.assertNotEqual(transient['config_fingerprint'], health['items'][0]['config_fingerprint'])

    def test_schema_migration_is_current(self):
        with WebStore(self.temp.name + '/web.sqlite3') as store:
            self.assertIn('resource_candidates', {row[0] for row in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")})
            self.assertEqual(store.schema_versions()[-1], WEB_SCHEMA_VERSION)


    def test_fingerprints_normalize_adapter_defaults_and_empty_health_is_valid(self):
        source = {key: value for key, value in SOURCES[0].items() if key != 'kind'}
        explicit = {**source, 'kind': 'html', 'search_param': 's', 'page_param': 'page'}
        self.assertEqual(source_fingerprint(source), source_fingerprint(explicit))
        self.assertEqual(self.hub.health([]), {'items': []})

class DiscoveryHubEvidenceTests(HubFixture, unittest.TestCase):
    def result(self, source, title='Example', suffix='', cloud_links=None, has_more=False):
        return {'items': [{'title': title, 'url': source['url'] + 'post' + suffix,
                           'cloud_links': cloud_links or [], 'cloud_type': 'quark' if cloud_links else ''}],
                'page': 1, 'next_page': 2 if has_more else None, 'has_more': has_more}

    def test_search_keeps_description_matches_even_when_title_does_not_contain_keyword(self):
        with patch('film_share.discovery_hub.resource_discovery.search', return_value=self.result(SOURCES[0], 'Another title', has_more=True)):
            result = self.hub.search(SOURCES[:1], 'description only keyword')
        self.assertEqual(len(result['items']), 1)
        self.assertTrue(result['has_more'])
        self.assertEqual(result['next_page'], 2)

    def test_concurrent_discovery_keeps_one_candidate_and_all_source_evidence(self):
        from concurrent.futures import ThreadPoolExecutor
        same_origin = {**SOURCES[1], 'url': SOURCES[0]['url']}
        def search(source, keyword, *, page=1):
            return self.result(source, suffix='?utm_source=' + source['id'])
        with patch('film_share.discovery_hub.resource_discovery.search', side_effect=search):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: self.hub.search([SOURCES[0], same_origin], 'Example'), range(4)))
        self.assertEqual(self.hub.candidates()['total'], 1)
        self.assertEqual(len({row['items'][0]['id'] for row in results}), 1)
        with WebStore(self.hub.path) as store:
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM resource_candidate_evidence').fetchone()[0], 2)

    def test_rss_pages_and_keywords_share_one_feed_read_until_ttl(self):
        feed_source = {**SOURCES[0], 'kind': 'rss'}
        feed = '<rss><channel>' + ''.join('<item><title>Example %d</title><link>https://one.example/%d</link></item>' % (index, index) for index in range(31)) + '</channel></rss>'
        with patch('film_share.resource_discovery._fetch', return_value=(feed_source['url'], feed)) as fetch:
            first = self.hub.search([feed_source], 'Example', page=1)
            second = self.hub.search([feed_source], 'Example', page=2)
            other = self.hub.search([feed_source], 'Example 30', page=1)
        self.assertEqual(len(first['items']), 30)
        self.assertEqual(len(second['items']), 1)
        self.assertEqual(len(other['items']), 1)
        self.assertFalse(second['has_more'])
        self.assertEqual(fetch.call_count, 1)

    def test_registered_is_projected_from_exact_share_identity_and_deleted_registration_clears(self):
        from film_share.resources import Resources
        resources = Resources(self.hub.path)
        one = self.result(SOURCES[0], cloud_links=['https://pan.quark.cn/s/exact?pwd=old'])
        with patch('film_share.discovery_hub.resource_discovery.search', return_value=one):
            self.hub.search(SOURCES[:1], 'Example')
        resources.save({'title': 'Different formal title', 'quark_url': 'https://pan.quark.cn/s/exact?pwd=old', 'description': '全2集'})
        current = self.hub.candidates()['items'][0]
        self.assertEqual(current['status'], 'registered')
        self.assertEqual(current['association']['title'], 'Different formal title')
        resources.delete(resources.all()[0]['id'])
        self.assertEqual(self.hub.candidates()['items'][0]['status'], 'new')
        resources.save({'title': 'Example', 'quark_url': 'https://pan.quark.cn/s/different', 'description': '全2集'})
        self.assertEqual(self.hub.candidates()['items'][0]['status'], 'new')

    def test_share_identity_ignores_client_folder_fragment_for_association(self):
        from film_share.resources import Resources
        resources = Resources(self.hub.path)
        resources.save({'title': 'Example', 'quark_url': 'https://pan.quark.cn/s/exact?pwd=old', 'description': '全2集'})
        item = self.result(SOURCES[0], cloud_links=['https://pan.quark.cn/s/exact?pwd=old#list/share/folder'])
        with patch('film_share.discovery_hub.resource_discovery.search', return_value=item):
            self.hub.search(SOURCES[:1], 'Example')
        self.assertEqual(self.hub.candidates()['items'][0]['status'], 'registered')

    def test_health_includes_disabled_sources_and_hides_raw_error_details(self):
        from film_share.resource_discovery import DiscoveryError
        disabled = {**SOURCES[1], 'enabled': False}
        with patch('film_share.discovery_hub.resource_discovery.probe', side_effect=DiscoveryError('secret response here', code='challenge')):
            self.hub.check_source(SOURCES[0], persist=True)
        result = self.hub.health([SOURCES[0], disabled])
        self.assertEqual(len(result['items']), 2)
        self.assertEqual(result['items'][0]['error_code'], 'challenge')
        self.assertEqual(result['items'][0]['consecutive_failures'], 1)
        self.assertTrue(result['items'][0]['last_failure_at'])
        self.assertNotIn('secret response', str(result))

    def test_search_cache_expires_and_reports_cache_reuse(self):
        clock = [0]
        with patch('film_share.discovery_hub.time.monotonic', side_effect=lambda: clock[0]), \
                patch('film_share.resource_discovery.search', return_value=self.result(SOURCES[0])) as search:
            first = self.hub.search(SOURCES[:1], 'Example')
            clock[0] = 119
            cached = self.hub.search(SOURCES[:1], 'Example')
            clock[0] = 121
            expired = self.hub.search(SOURCES[:1], 'Example')
        self.assertFalse(first['sources'][0]['cached'])
        self.assertTrue(cached['sources'][0]['cached'])
        self.assertFalse(expired['sources'][0]['cached'])
        self.assertEqual(search.call_count, 2)

    def test_ambiguous_registered_share_keeps_choices(self):
        from film_share.resources import Resources
        resources = Resources(self.hub.path)
        for title in ('One', 'Two'):
            resources.save({'title': title, 'quark_url': 'https://pan.quark.cn/s/exact', 'description': '全2集'})
        with patch('film_share.resource_discovery.search', return_value=self.result(SOURCES[0], cloud_links=['https://pan.quark.cn/s/exact'])):
            current = self.hub.search(SOURCES[:1], 'Example')['items'][0]
        self.assertTrue(current['association']['ambiguous'])
        self.assertEqual(len(current['association']['matches']), 2)
        self.assertEqual(current['status'], 'new')
        self.assertEqual(self.hub.candidates(status='registered')['total'], 0)

    def test_candidate_filters_search_tags_and_all_identified_drives(self):
        item = {**self.result(SOURCES[0])['items'][0], 'tags': ['独家标签'],
                'cloud_links': ['https://pan.baidu.com/s/b', 'https://pan.quark.cn/s/q'], 'cloud_type': 'baidu'}
        with patch('film_share.resource_discovery.search', return_value={'items': [item]}):
            self.hub.search(SOURCES[:1], 'Example')
        self.assertEqual(self.hub.candidates(drive='quark')['total'], 1)
        self.assertEqual(self.hub.candidates(drive='transferable')['total'], 1)
        self.assertEqual(self.hub.candidates(drive='other')['total'], 0)
        self.assertEqual(self.hub.candidates(search='独家标签')['total'], 1)

    def test_candidate_other_drive_filter_keeps_non_transferable_evidence_visible(self):
        item = {**self.result(SOURCES[0])['items'][0], 'cloud_links': ['https://pan.xunlei.com/s/example'],
                'cloud_type': 'xunlei'}
        with patch('film_share.resource_discovery.search', return_value={'items': [item]}):
            self.hub.search(SOURCES[:1], 'Example')
        self.assertEqual(self.hub.candidates(drive='other')['total'], 1)
        self.assertEqual(self.hub.candidates(drive='transferable')['total'], 0)

    def test_inspect_enriches_existing_candidate_with_share_evidence(self):
        with patch('film_share.resource_discovery.search', return_value=self.result(SOURCES[0])):
            item = self.hub.search(SOURCES[:1], 'Example')['items'][0]
        self.hub.remember_detail(SOURCES[0], {'title': 'Example', 'source_page': item['url'],
                                            'quark_url': 'https://pan.quark.cn/s/detail', 'baidu_url': '', 'poster_url': ''})
        reopened = self.hub.candidates()['items'][0]
        self.assertEqual(reopened['id'], item['id'])
        self.assertEqual(reopened['cloud_links'], ['https://pan.quark.cn/s/detail'])
        self.assertTrue(reopened['sources'])

    def test_partial_summary_does_not_erase_inspected_drive_evidence(self):
        self.hub.remember_detail(SOURCES[0], {'title': 'Example', 'source_page': SOURCES[0]['url'] + 'post',
                                            'quark_url': 'https://pan.quark.cn/s/detail',
                                            'baidu_url': 'https://pan.baidu.com/s/detail'})
        summary = self.result(SOURCES[0], cloud_links=['https://pan.quark.cn/s/detail'])
        with patch('film_share.resource_discovery.search', return_value=summary):
            current = self.hub.search(SOURCES[:1], 'Example')['items'][0]
        self.assertEqual(set(current['cloud_links']), {'https://pan.baidu.com/s/detail', 'https://pan.quark.cn/s/detail'})
        self.assertEqual(self.hub.candidates(drive='baidu')['total'], 1)

    def test_prefill_uses_latest_observed_share_for_replacement(self):
        old = 'https://pan.quark.cn/s/old-evidence'
        new = 'https://pan.quark.cn/s/new-evidence'
        first = self.result(SOURCES[0], cloud_links=[old])
        with patch('film_share.resource_discovery.search', return_value=first):
            item = self.hub.search(SOURCES[:1], 'Example')['items'][0]
        second = self.result(SOURCES[0], cloud_links=[new])
        second['items'][0]['url'] = item['url']
        # DiscoveryHub intentionally caches identical source/keyword reads for
        # two minutes; clear only this fixture's cache to model a later poll.
        self.hub._cache.clear()
        with patch('film_share.resource_discovery.search', return_value=second):
            self.hub.search(SOURCES[:1], 'Example')

        detail = self.hub.prefill(item['id'], SOURCES[:1], source_id='one', source_url=item['url'])
        self.assertEqual(detail['quark_url'], new)

    def test_malformed_historical_evidence_does_not_abort_fresh_upsert(self):
        old = self.result(SOURCES[0], cloud_links=['https://pan.quark.cn/s/old-evidence'])
        with patch('film_share.discovery_hub.resource_discovery.search', return_value=old):
            item = self.hub.search(SOURCES[:1], 'Example')['items'][0]

        with WebStore(self.hub.path) as store, store.db:
            store.db.execute(
                'UPDATE resource_candidate_evidence SET evidence=? WHERE candidate_id=?',
                ('{malformed', item['id']))

        fresh = self.result(SOURCES[0], cloud_links=['https://pan.quark.cn/s/fresh-evidence'])
        fresh['items'][0]['url'] = item['url']
        self.hub._cache.clear()
        with patch('film_share.discovery_hub.resource_discovery.search', return_value=fresh):
            result = self.hub.search(SOURCES[:1], 'Example')

        self.assertEqual(result['items'][0]['id'], item['id'])
        # The public candidate intentionally retains its historical aggregate;
        # the replacement draft below must use the current observation.
        self.assertEqual(set(result['items'][0]['cloud_links']), {
            'https://pan.quark.cn/s/old-evidence', 'https://pan.quark.cn/s/fresh-evidence'})
        detail = self.hub.prefill(item['id'], SOURCES[:1], source_id='one', source_url=item['url'])
        self.assertEqual(detail['quark_url'], 'https://pan.quark.cn/s/fresh-evidence')

    def test_fresh_search_does_not_return_other_source_history(self):
        second_source = {**SOURCES[1], 'url': SOURCES[0]['url']}
        old = 'https://pan.quark.cn/s/old-source-history'
        new = 'https://pan.quark.cn/s/new-source-current'
        first = self.result(SOURCES[0], cloud_links=[old])
        with patch('film_share.resource_discovery.search', return_value=first):
            self.hub.search(SOURCES[:1], 'Example')
        current = self.result(second_source, cloud_links=[new])
        with patch('film_share.resource_discovery.search', return_value=current):
            fresh = self.hub.search([second_source], 'Example', fresh=True)
        self.assertEqual(len(fresh['items']), 1)
        self.assertEqual(fresh['items'][0]['cloud_links'], [new])
        self.assertEqual(fresh['items'][0]['sources'][0]['source_id'], 'two')

    def test_candidate_association_indexes_registration_shares_once(self):
        from film_share.resources import Resources
        from film_share import discovery_hub
        resources = Resources(self.hub.path)
        for index in range(30):
            resources.save({'title': f'Registered {index}', 'quark_url': f'https://pan.quark.cn/s/{index}', 'description': '全2集'})
        self.hub._upsert([self.hub._safe_item(SOURCES[0], {'title': f'Candidate {index}',
                          'url': f'https://one.example/post/{index}', 'cloud_links': [f'https://pan.quark.cn/s/{index}']})
                          for index in range(100)])
        with patch('film_share.discovery_hub._share_identity', wraps=discovery_hub._share_identity) as identity:
            result = self.hub.candidates(status='registered')
        self.assertEqual(result['total'], 30)
        self.assertLessEqual(identity.call_count, 150)

class DiscoveryDraftTests(unittest.TestCase):
    def setUp(self):
        from film_share.web_services import WebApp
        self.temp = tempfile.TemporaryDirectory()
        self.app = WebApp(self.temp.name)
        self.app.save_sources({'sources': SOURCES})

    def tearDown(self):
        self.app.deliveries.close()
        self.temp.cleanup()

    def test_preview_checks_current_unsaved_url_without_changing_saved_health(self):
        draft = {**SOURCES[0], 'url': 'https://draft.example/feed', 'kind': 'rss'}
        with patch('film_share.resource_discovery._fetch', return_value=(draft['url'], '<rss><channel /></rss>')) as fetch:
            checked = self.app.check_resource_source({'source': draft})
        self.assertEqual(fetch.call_args.args[0], draft['url'])
        self.assertEqual(checked['status'], 'available')
        self.assertEqual(self.app.resource_source_health()['items'][0]['status'], 'unknown')

    def test_draft_rejects_credentials_private_hosts_and_extra_headers_before_fetch(self):
        with patch('film_share.resource_discovery._fetch', side_effect=AssertionError('network forbidden')):
            for draft in ({**SOURCES[0], 'headers': {'Cookie': 'secret'}},
                          {**SOURCES[0], 'url': 'https://user:password@one.example/'},
                          {**SOURCES[0], 'url': 'https://127.0.0.1/'},
                          {**SOURCES[0], 'page_param': 'bad&key'},
                          {**SOURCES[0], 'id': 'a' * 101}):
                with self.subTest(draft=draft), self.assertRaises(ValueError):
                    self.app.check_resource_source({'source': draft})

    def test_multisource_payload_and_legacy_search_have_durable_ids(self):
        with patch('film_share.resource_discovery.search', return_value={'items': [{'title': 'Example', 'url': 'https://one.example/post'}], 'page': 1, 'has_more': False, 'next_page': None}):
            result = self.app.discover_resource('search', {'source_ids': ['one', 'two'], 'keyword': 'Example'})
            legacy = self.app.discover_resource('search', {'source_id': 'one', 'keyword': 'Example'})
        self.assertEqual(result['items'][0]['id'], legacy['items'][0]['id'])
        self.assertEqual(legacy['source_id'], 'one')
        self.assertEqual(len(result['sources']), 2)
        self.assertEqual(self.app.discovery_candidates()['total'], 1)
        for payload in ({'source_ids': [], 'keyword': 'x'}, {'source_ids': ['one', 'one'], 'keyword': 'x'},
                        {'source_ids': ['missing'], 'keyword': 'x'}, {'source_ids': ['one'], 'source_id': 'one', 'keyword': 'x'}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.app.discover_resource('search', payload)

    def test_followup_replacement_search_prefills_current_source_evidence(self):
        item = {'id': 7, 'title': 'Example', 'sources': [
            {'source_id': 'one', 'source_url': 'https://one.example/post'}
        ]}
        detail = {'title': 'Example', 'description': '1080p 共3集',
                  'quark_url': 'https://pan.quark.cn/s/current-evidence',
                  'baidu_url': '', 'source_page': 'https://one.example/post'}
        with patch.object(self.app.discovery, 'search', return_value={
                'items': [item], 'sources': [{'source_id': 'one', 'status': 'available'}]}) as search, \
             patch.object(self.app.discovery, 'prefill', return_value=detail) as prefill:
            result = self.app._search_replacement_sources({'title': 'Example', 'drive': 'quark'})
        self.assertEqual(result['items'][0]['quark_url'], detail['quark_url'])
        self.assertEqual(result['items'][0]['candidate_id'], 7)
        search.assert_called_once()
        prefill.assert_called_once()

class DiscoveryFeedTests(unittest.TestCase):
    def test_full_final_feed_page_does_not_claim_more_results(self):
        from film_share import resource_discovery as discovery
        source = {**SOURCES[0], 'kind': 'rss'}
        feed = '<rss><channel>' + ''.join('<item><title>Example %d</title><link>https://one.example/%d</link></item>' % (index, index) for index in range(30)) + '</channel></rss>'
        with patch.object(discovery, '_fetch', return_value=(source['url'], feed)):
            result = discovery.search(source, 'Example')
        self.assertFalse(result['has_more'])
        self.assertIsNone(result['next_page'])

    def test_probe_rejects_xml_that_is_not_rss_or_atom(self):
        from film_share import resource_discovery as discovery
        source = {**SOURCES[0], 'kind': 'rss'}
        with patch.object(discovery, '_fetch', return_value=(source['url'], '<configuration><item><title>fake</title></item></configuration>')):
            with self.assertRaises(discovery.DiscoveryError) as caught:
                discovery.probe(source)
        self.assertEqual(caught.exception.code, 'invalid_feed')

    def test_atom_prefers_alternate_link_and_category_term(self):
        from film_share import resource_discovery as discovery
        source = {**SOURCES[0], 'kind': 'rss'}
        atom = '''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Example</title>
        <link rel="self" href="https://one.example/api/1"/><link rel="alternate" href="https://one.example/post/1"/>
        <summary>Example summary</summary><category term="Drama"/><updated>2026-11-15</updated></entry></feed>'''
        with patch.object(discovery, '_fetch', return_value=(source['url'], atom)):
            result = discovery.search(source, 'Example')
        self.assertEqual(result['items'][0]['url'], 'https://one.example/post/1')
        self.assertEqual(result['items'][0]['tags'], ['Drama'])


if __name__ == '__main__':
    unittest.main()
