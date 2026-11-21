"""Automatic selection stays read-only apart from its own candidate history."""
import json
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch

from film_share.web_store import WebStore

try:
    from film_share.auto_selection import AutoSelection
except ImportError:
    AutoSelection = None


def hot(title, number=1):
    return {'provider_key': f'douban:{number}', 'title': title, 'media_type': 'tv',
            'rank': number, 'poster_url': '', 'provider_url': f'https://movie.douban.com/subject/{number}/'}


class AutoSelectionTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(AutoSelection, 'automatic selection core has not been implemented')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = self.temp.name + '/web.sqlite3'
        self.library = {'ready': True, 'reason': '', 'titles': [], 'registered_titles': [], 'revision': 'one'}
        self.hot_items = [hot('测试剧目')]
        self.hot_calls = []
        self.search_calls = []
        self.results = {}
        self.objects = []
        self.addCleanup(self.stop_all)
        with WebStore(self.path) as store:
            store.update({'resource_sources': [{'id': name, 'kind': 'html', 'url': 'https://fixture.example', 'enabled': True}
                                               for name in ('one', 'two', 'dual')]})
        self.selector = self.make()

    def stop_all(self):
        for selector in self.objects:
            selector.stop()

    def hot_reader(self, kinds, limit=30):
        self.hot_calls.append((kinds, limit))
        return {'items': self.hot_items, 'providers': [{'name': 'fixture', 'status': 'available'}]}

    def searcher(self, title):
        self.search_calls.append(title)
        return self.results.get(title, {'items': [], 'sources': [{'id': 'fixture', 'status': 'available'}]})

    def make(self, **overrides):
        selector = AutoSelection(self.path, overrides.get('hot_reader', self.hot_reader),
                                 overrides.get('searcher', self.searcher),
                                 overrides.get('library_reader', lambda: dict(self.library)))
        self.objects.append(selector)
        return selector

    def evidence(self, title, drives=('quark',), source='one', url=None, identifier=None):
        with WebStore(self.path) as store:
            if identifier is None:
                url = url or 'https://fixture.example/' + uuid.uuid4().hex
                identifier = store.db.execute('INSERT INTO resource_candidates(candidate_key,title,url) VALUES (?,?,?)',
                                              (url, title, url)).lastrowid
            else:
                url = url or store.db.execute('SELECT url FROM resource_candidates WHERE id=?', (identifier,)).fetchone()[0]
            links = [f'https://pan.baidu.com/s/fixture{identifier}' if drive == 'baidu'
                     else f'https://pan.quark.cn/s/fixture{identifier}' if drive == 'quark'
                     else 'https://115.com/s/fixture' for drive in drives]
            data = {'title': title, 'cloud_links': links, 'url': url,
                    'source_identity': ['html', 'https://fixture.example', '']}
            store.db.execute('INSERT INTO resource_candidate_evidence(candidate_id,source_id,source_url,evidence) VALUES (?,?,?,?)',
                             (identifier, source, url, json.dumps(data)))
            store.db.commit()
        return {'id': identifier, 'title': title, 'cloud_links': links, 'status': 'new'}

    def result(self, title, *candidates, sources=None):
        self.results[title] = {'items': list(candidates), 'sources': sources or [{'id': 'fixture', 'status': 'available'}]}

    def run_done(self, selector=None):
        selector = selector or self.selector
        result = selector.request_run()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            run = next((r for r in selector.state()['runs'] if r['id'] == result['run_id']), None)
            if run and run['status'] not in ('queued', 'running'):
                return run
            time.sleep(.01)
        self.fail('background selection did not finish')

    def test_default_settings_do_not_contact_network_on_start(self):
        state = self.selector.state()
        self.assertEqual(state['settings'], {'enabled': True, 'daily_limit': 1, 'run_time': '09:00', 'kinds': ['movie', 'tv']})
        self.assertGreater(state['status']['next_run_at'], datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'))
        self.selector.start()
        time.sleep(.04)
        self.assertEqual(self.hot_calls, [])
        self.assertEqual(self.search_calls, [])

    def test_settings_validation_and_persistence(self):
        settings = {'enabled': True, 'daily_limit': 10, 'run_time': '23:15', 'kinds': ['tv']}
        self.selector.configure(settings)
        self.assertEqual(self.make().state()['settings'], settings)
        for invalid in ({'daily_limit': True}, {'daily_limit': 0}, {'daily_limit': 11}, {'run_time': '9:00'},
                        {'run_time': '24:00'}, {'kinds': []}, {'kinds': ['music']}, {'enabled': 1}, {'unknown': 'value'}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.selector.configure(invalid)

    def test_exact_library_and_registered_names_skip_without_search(self):
        self.hot_items = [hot('测试剧目', 1), hot('另一个作品', 2), hot('新作品', 3)]
        self.library.update(titles=['测-试 剧目'], registered_titles=['另一个作品'])
        candidate = self.evidence('新作品')
        self.result('新作品', candidate)
        self.assertEqual(self.run_done()['status'], 'completed')
        self.assertEqual(self.search_calls, ['新作品'])
        rows = {row['title']: row for row in self.selector.state()['items']}
        self.assertEqual(rows['测试剧目']['status'], 'existing')
        self.assertEqual(rows['另一个作品']['status'], 'registered')
        self.assertEqual(rows['新作品']['candidate_ids'], [candidate['id']])

    def test_incomplete_library_blocks_before_hot_reader(self):
        self.library.update(ready=False, reason='目录尚未扫描完整')
        self.assertEqual(self.run_done()['status'], 'blocked')
        self.assertEqual(self.hot_calls, [])
        self.assertIn('目录尚未扫描完整', self.selector.state()['status']['issues'])

    def test_similar_library_title_requires_review_without_spending_quota(self):
        self.library['titles'] = ['测试剧目第二季']
        self.hot_items = [hot('测试剧目'), hot('全新电影', 2)]
        self.result('全新电影', self.evidence('全新电影'))
        self.run_done()
        rows = {item['title']: item for item in self.selector.state()['items']}
        self.assertEqual(rows['测试剧目']['status'], 'review')
        self.assertEqual(rows['全新电影']['status'], 'pending')
        self.assertEqual(self.search_calls, ['全新电影'])

    def test_dual_drive_same_evidence_is_preferred_and_exposed(self):
        single = self.evidence('测试剧目')
        dual = self.evidence('测试剧目', ('baidu', 'quark'), source='dual')
        self.result('测试剧目', single, dual)
        self.run_done()
        item = self.selector.state()['items'][0]
        self.assertEqual(item['status'], 'review')
        self.assertEqual(item['drives'], ['baidu', 'quark'])
        self.assertEqual(item['candidate_ids'], [dual['id'], single['id']])
        self.assertEqual(item['candidates'][0]['source_id'], 'dual')
        self.assertIn('source_url', item['candidates'][0])

    def test_multiple_valid_sources_are_kept_for_review(self):
        first = self.evidence('测试剧目', ('quark',), source='one')
        second = self.evidence('测试剧目', ('baidu', 'quark'), source='dual')
        self.result('测试剧目', first, second)
        self.run_done()
        item = self.selector.state()['items'][0]
        self.assertEqual(item['status'], 'review')
        self.assertEqual(item['candidate_ids'], [second['id'], first['id']])
        self.assertEqual([candidate['source_id'] for candidate in item['candidates']], ['dual', 'one'])
        self.assertIn('多个', item['reason'])

    def test_merged_candidate_links_do_not_fabricate_dual_evidence(self):
        candidate = self.evidence('测试剧目', ('quark',))
        extra = self.evidence('测试剧目', ('baidu',), source='two', identifier=candidate['id'])
        candidate['cloud_links'] += extra['cloud_links']
        self.result('测试剧目', candidate)
        self.run_done()
        self.assertEqual(len(self.selector.state()['items'][0]['drives']), 1)

    def test_wrong_title_and_unsupported_drive_are_not_selected(self):
        self.hot_items = [hot('测试剧目'), hot('新作品', 2)]
        self.result('测试剧目', self.evidence('测试剧目第二季', ('baidu', 'quark')))
        self.result('新作品', self.evidence('新作品', ('115',)))
        self.run_done()
        rows = {item['title']: item for item in self.selector.state()['items']}
        self.assertEqual(rows['测试剧目']['status'], 'review')
        self.assertEqual(rows['新作品']['status'], 'unsupported')
        self.assertFalse(any(item['selected_at'] for item in rows.values()))

    def test_partial_source_failure_is_recorded_while_single_drive_succeeds(self):
        self.result('测试剧目', self.evidence('测试剧目'), sources=[
            {'id': 'one', 'status': 'available'}, {'id': 'two', 'status': 'error', 'error': 'timeout'}])
        run = self.run_done()
        self.assertEqual(run['status'], 'partial')
        self.assertTrue(any('two' in issue and 'timeout' in issue for issue in run['issues']))
        self.assertEqual(self.selector.state()['items'][0]['status'], 'pending')

    def test_retry_failed_items_reuses_title_and_bypasses_daily_quota(self):
        self.result('测试剧目', sources=[{'id': 'one', 'status': 'error', 'error': 'timeout'}])
        first = self.run_done()
        self.assertEqual(first['status'], 'blocked')
        candidate = self.evidence('测试剧目')
        self.result('测试剧目', candidate)
        retry = self.selector.request_retry_failed()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            run = next((row for row in self.selector.state()['runs'] if row['id'] == retry['run_id']), None)
            if run and run['status'] not in ('queued', 'running'):
                break
            time.sleep(.01)
        self.assertEqual(run['status'], 'completed')
        self.assertEqual(run['trigger'], 'retry')
        item = next(row for row in self.selector.state()['items'] if row['title'] == '测试剧目')
        self.assertEqual(item['status'], 'pending')
        self.assertEqual(self.search_calls, ['测试剧目', '测试剧目'])

    def test_successful_hot_fallback_remains_visible_in_run_record(self):
        selector = self.make(hot_reader=lambda kinds,limit=30: {
            'items':self.hot_items,'providers':[dict(media_type='tv',status='available',
                source='douban_search_subjects',fallback=True,primary_error_code='blocked',
                primary_error='近期榜需要验证')]})
        self.result('测试剧目',self.evidence('测试剧目'))
        run = self.run_done(selector)
        self.assertEqual(run['status'],'completed')
        self.assertTrue(any('兼容热门榜' in issue and '剧集' in issue for issue in run['issues']))

    def test_all_source_failures_are_distinct_from_no_result(self):
        self.result('测试剧目', sources=[{'id': 'two', 'status': 'error', 'error': 'timeout'}])
        run = self.run_done()
        self.assertTrue(run['issues'])
        self.assertEqual(run['status'], 'blocked')
        self.assertEqual(self.selector.state()['items'][0]['status'], 'error')

    def test_daily_limit_and_stable_provider_dedup_survive_reopen(self):
        self.hot_items = [hot('测试剧目'), hot('新作品', 2)]
        for title in ('测试剧目', '新作品'):
            self.result(title, self.evidence(title))
        self.run_done()
        self.run_done(self.make())
        self.assertEqual(len([i for i in self.selector.state()['items'] if i['selected_at']]), 1)
        item = next(i for i in self.selector.state()['items'] if i['selected_at'])
        self.selector.set_status({'id': item['id'], 'status': 'ignored'})
        self.selector.configure({'daily_limit': 2})
        self.run_done()
        selected = [i for i in self.selector.state()['items'] if i['selected_at']]
        self.assertEqual(len(selected), 2)
        self.assertEqual(len({i['provider_key'] for i in selected}), 2)
        self.assertEqual(len([i for i in selected if i['status'] == 'ignored']), 1)
        self.selector.set_status({'id': item['id'], 'status': 'pending'})
        self.assertEqual(next(i for i in self.selector.state()['items'] if i['id'] == item['id'])['status'], 'pending')

    def test_request_is_async_and_duplicate_click_reuses_active_run(self):
        entered, release = threading.Event(), threading.Event()
        def blocking(kinds, limit=30):
            entered.set()
            release.wait(2)
            return {'items': [], 'providers': []}
        selector = self.make(hot_reader=blocking)
        started = time.monotonic()
        first = selector.request_run()
        self.assertLess(time.monotonic() - started, .3)
        self.assertTrue(entered.wait(1))
        second = self.selector.request_run()
        self.assertEqual(first['run_id'], second['run_id'])
        release.set()

    def test_reconfigure_during_network_discards_old_result(self):
        entered, release = threading.Event(), threading.Event()
        def blocking(title):
            entered.set()
            release.wait(2)
            return self.results[title]
        selector = self.make(searcher=blocking)
        self.result('测试剧目', self.evidence('测试剧目'))
        request = selector.request_run()
        self.assertTrue(entered.wait(1))
        selector.configure({'daily_limit': 2})
        release.set()
        time.sleep(.1)
        self.assertFalse(selector.state()['items'])
        run = next(r for r in selector.state()['runs'] if r['id'] == request['run_id'])
        self.assertEqual(run['status'], 'cancelled')

    def test_stop_during_network_discards_old_result(self):
        entered, release = threading.Event(), threading.Event()
        def blocking(title):
            entered.set()
            release.wait(2)
            return self.results[title]
        selector = self.make(searcher=blocking)
        self.result('测试剧目', self.evidence('测试剧目'))
        selector.request_run()
        self.assertTrue(entered.wait(1))
        selector.stop()
        release.set()
        time.sleep(.08)
        self.assertFalse(selector.state()['items'])

    def test_stopped_worker_cannot_enqueue_due_schedule_after_claim_returns(self):
        entered, release = threading.Event(), threading.Event()
        def stalled_claim():
            entered.set()
            release.wait(5)
            return None
        with self.selector._db() as db:
            db.execute("UPDATE auto_selection_control SET next_run_at='2000-01-01T00:00:00.000Z'")
        with patch.object(self.selector,'_claim',side_effect=stalled_claim):
            self.selector.start()
            self.assertTrue(entered.wait(1))
            try:
                self.selector.stop()
            finally:
                release.set()
                self.selector._thread.join(1)
        self.assertEqual(self.selector.state()['runs'],[])
        self.assertEqual(self.selector.state()['status']['next_run_at'],'2000-01-01T00:00:00.000Z')

    def test_library_revision_change_prevents_save(self):
        def search(title):
            self.library['revision'] = 'two'
            return self.results[title]
        selector = self.make(searcher=search)
        self.result('测试剧目', self.evidence('测试剧目'))
        self.assertEqual(self.run_done(selector)['status'], 'blocked')
        self.assertFalse(selector.state()['items'])

    def test_expired_run_is_interrupted_on_reopen_and_not_replayed(self):
        with WebStore(self.path) as store:
            store.db.execute("INSERT INTO auto_selection_runs(config_revision,trigger,day,status,owner_id,lease_until,created_at) VALUES (1,'manual','2026-01-01','running','dead','2000-01-01T00:00:00Z','2000-01-01T00:00:00Z')")
            store.db.commit()
        reopened = self.make()
        self.assertEqual(reopened.state()['runs'][0]['status'], 'interrupted')
        reopened.start()
        time.sleep(.04)
        self.assertFalse(self.hot_calls)

    def test_callback_deadline_fails_instead_of_renewing_forever(self):
        release = threading.Event()
        def blocking(kinds, limit=30):
            release.wait(2)
            return {'items': [], 'providers': []}
        selector = self.make(hot_reader=blocking)
        with patch('film_share.auto_selection.STEP_TIMEOUT', .05):
            self.assertEqual(self.run_done(selector)['status'], 'failed')
        release.set()
        self.assertTrue(any('超时' in issue for issue in selector.state()['status']['issues']))

    def test_no_business_records_or_transfer_queue_are_created(self):
        self.result('测试剧目', self.evidence('测试剧目'))
        self.run_done()
        with closing(sqlite3.connect(self.path)) as db:
            for table in ('transfer_runs', 'transfer_task_links', 'integration_repairs'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('works', tables)
            self.assertNotIn('discovered_resources', tables)

    def test_changed_or_disabled_source_cannot_select_old_evidence(self):
        self.result('测试剧目', self.evidence('测试剧目'))
        with WebStore(self.path) as store:
            store.update({'resource_sources': [{'id': 'one', 'kind': 'html', 'url': 'https://new.example', 'enabled': True}]})
        self.run_done()
        self.assertEqual(self.selector.state()['items'][0]['status'], 'review')

    def test_no_enabled_sources_blocks_before_hot_reader(self):
        with WebStore(self.path) as store:
            store.update({'resource_sources': [{'id': 'one', 'enabled': False}]})
        self.assertEqual(self.run_done()['status'], 'blocked')
        self.assertEqual(self.hot_calls, [])

    def test_library_title_appearing_during_search_does_not_select(self):
        def search(title):
            self.library['titles'] = [title]
            return self.results[title]
        selector = self.make(searcher=search)
        self.result('测试剧目', self.evidence('测试剧目'))
        self.run_done(selector)
        self.assertEqual(selector.state()['items'][0]['status'], 'existing')

    def test_schedule_uses_shanghai_time_and_concurrent_enqueue_is_unique(self):
        fixed = datetime(2026, 11, 16, 0, 30, tzinfo=timezone.utc)
        with patch('film_share.auto_selection._utcnow', return_value=fixed):
            self.selector.configure({'run_time': '10:00'})
            self.assertEqual(self.selector.state()['status']['next_run_at'], '2026-11-16T02:00:00.000Z')
        self.selector.configure({'run_time': '09:00'})
        with WebStore(self.path) as store:
            store.db.execute("UPDATE auto_selection_control SET next_run_at='2000-01-01T01:00:00Z'")
            store.db.commit()
        other = self.make()
        results = []
        threads = [threading.Thread(target=lambda s=s: results.append(s._enqueue('scheduled'))) for s in (self.selector, other)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.selector.state()['runs']), 1)
        self.assertEqual(len({r['run_id'] for r in results if r}), 1)

    def test_hot_provider_failure_is_explained_without_fake_selection(self):
        selector = self.make(hot_reader=lambda kinds, limit=30: {'items': [], 'providers': [
            {'name': 'douban', 'status': 'error', 'error': 'timeout'}]})
        run = self.run_done(selector)
        self.assertEqual(run['status'], 'failed')
        self.assertTrue(any('douban' in issue for issue in run['issues']))
        self.assertFalse(selector.state()['items'])

    def test_reclaimed_expired_run_cannot_accept_late_network_result(self):
        entered, release = threading.Event(), threading.Event()
        def blocking(title):
            entered.set()
            release.wait(2)
            return self.results[title]
        selector = self.make(searcher=blocking)
        self.result('测试剧目', self.evidence('测试剧目'))
        request = selector.request_run()
        self.assertTrue(entered.wait(1))
        with WebStore(self.path) as store:
            store.db.execute("UPDATE auto_selection_runs SET lease_until='2000-01-01T00:00:00Z' WHERE id=?", (request['run_id'],))
            store.db.commit()
        other = self.make()
        release.set()
        time.sleep(.1)
        self.assertFalse(other.state()['items'])
        self.assertEqual(other.state()['runs'][0]['status'], 'interrupted')

    def test_ignore_cannot_restore_nonselected_review_as_chosen(self):
        self.library['titles'] = ['测试剧目第二季']
        self.run_done()
        item = self.selector.state()['items'][0]
        self.selector.set_status({'id': item['id'], 'status': 'ignored'})
        with self.assertRaises(ValueError):
            self.selector.set_status({'id': item['id'], 'status': 'pending'})

    def test_get_item_supports_older_records_and_rejects_invalid_id(self):
        self.result('测试剧目', self.evidence('测试剧目'))
        self.run_done()
        item = self.selector.state()['items'][0]
        self.assertEqual(self.selector.get_item(item['id'])['candidates'], item['candidates'])
        for identifier in (None, True, '1', -1, 999):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                self.selector.get_item(identifier)

    def test_distinct_hot_provider_ids_with_same_title_require_review(self):
        self.selector.configure({'daily_limit': 2})
        self.hot_items = [hot('测试剧目'), hot('测试剧目', 2)]
        self.result('测试剧目', self.evidence('测试剧目'))
        self.run_done()
        items = self.selector.state()['items']
        self.assertEqual(len(items), 2)
        self.assertTrue(all(item['status'] == 'review' for item in items))
        self.assertEqual(self.search_calls, [])

    def test_midnight_counts_quota_on_actual_shanghai_selection_day(self):
        clock = [datetime(2026, 11, 16, 15, 59, 59, tzinfo=timezone.utc)]
        def search(title):
            clock[0] = datetime(2026, 11, 16, 16, 0, 1, tzinfo=timezone.utc)
            return self.results[title]
        selector = self.make(searcher=search)
        self.hot_items = [hot('测试剧目'), hot('新作品', 2)]
        for title in ('测试剧目', '新作品'):
            self.result(title, self.evidence(title))
        with patch('film_share.auto_selection._utcnow', side_effect=lambda: clock[0]):
            self.run_done(selector)
            self.run_done(selector)
        selected = [item for item in selector.state()['items'] if item['selected_at']]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]['day'], '2026-11-17')


if __name__ == '__main__':
    unittest.main()
