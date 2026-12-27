"""Submission regressions use fictional accounts and the real SQLite/client boundary."""
import json
import re
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from film_share.cas_client import CasClient
from film_share.episodes import MAX_EPISODES
from film_share.models import Drive, Folder
from film_share.resources import Resources
from film_share.store import Store


class EngineFixture:
    def __init__(self):
        self.accounts = [{'name': 'q', 'drive_type': 'quark', 'enabled': True},
                         {'name': 'b', 'drive_type': 'baidu', 'enabled': True}]
        self.tasks, self.writes = [], []
        self.failure = None
        self.lock = threading.Lock()

    def transport(self, method, path, body):
        with self.lock:
            if method == 'GET' and path == '/api/binding/capabilities':
                return 404, b'{}'
            if path == '/data':
                return 200, json.dumps({'success': True, 'data': {
                    'accounts': self.accounts, 'tasklist': self.tasks}}).encode()
            self.writes.append((path, body))
            if self.failure == path:
                raise TimeoutError
            if path == '/api/add_task':
                self.tasks.append(dict(body))
                return 200, b'{"success":true,"data":{}}'
            if path == '/run_script_now':
                return 200, b'data: execution output\n\ndata: [DONE]\n\n'
            raise AssertionError(path)

    def client(self):
        return CasClient('http://fictional-engine.local', 'fictional-token', self.transport)


class ResourceSubmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core_path = str(Path(self.temp.name) / 'core.sqlite3')
        self.resources = Resources(str(Path(self.temp.name) / 'resources.sqlite3'))
        self.store = Store(self.core_path)
        self.addCleanup(self.store.close)
        self.engine = EngineFixture()
        self.settings = {'quark_account': 'q', 'quark_save_path': '/影视',
                         'baidu_account': 'b', 'baidu_save_path': '/影视'}
        self.accounts = [{'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True},
                         {'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True}]

    def resource(self, **changes):
        return self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1,
            'description': '全24集', 'quark_url': 'https://pan.quark.cn/s/fictional?pwd=1234',
            'quark_folder': '示-例-据（原名）', **changes})

    def submit(self, resource, **kwargs):
        return self.resources.submit(resource['id'], self.settings, self.accounts,
            self.store, self.engine.client(), service='fictional-service', **kwargs)

    def test_once_executes_only_explicit_task_without_persisting_a_schedule(self):
        result = self.submit(self.resource())
        self.assertEqual(result['results'][0]['status'], 'submitted')
        self.assertTrue(result['submitted'])
        self.assertFalse(result['completion_verified'])
        self.assertEqual(self.engine.tasks, [])
        self.assertEqual([path for path, _ in self.engine.writes], ['/run_script_now'])
        tasks = self.engine.writes[0][1]['tasklist']
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]['taskname'], '示例剧')
        self.assertEqual(tasks[0]['savepath'], '/影视/示-例-据（原名）')
        self.assertEqual(tasks[0]['replace'], '')
        self.assertEqual(tasks[0]['account_name'], 'q')

    def test_both_drives_keep_the_formal_title_in_preview_saved_tasks_and_execution(self):
        row = self.resource(description='连载中', baidu_url='https://pan.baidu.com/s/1sample', baidu_folder='百度原目录')
        preview = self.resources.plan(row['id'], self.settings, self.accounts, formal_title='共同正式片名')
        self.assertEqual([t['payload']['taskname'] for t in preview['tasks']], ['共同正式片名'] * 2)
        self.submit(row, formal_title='共同正式片名')
        self.assertEqual([t['taskname'] for t in self.engine.tasks], ['共同正式片名'] * 2)
        self.assertEqual({t['account_name'] for t in self.engine.tasks}, {'b', 'q'})
        for route, payload in self.engine.writes:
            if route == '/run_script_now':
                self.assertEqual(payload['tasklist'][0]['taskname'], '共同正式片名')
        writes = len(self.engine.writes)
        self.submit(row, formal_title='新正式片名')
        self.assertEqual(len(self.engine.writes), writes)

    def test_same_drive_source_failure_falls_back_to_next_source(self):
        class FallbackClient:
            def __init__(self):
                self.calls = []

            def read_data(self):
                return {'accounts': [{'name': 'b', 'drive_type': 'baidu', 'enabled': True}], 'tasklist': []}

            def run_tasks(self, tasks):
                self.calls.append(tasks[0]['shareurl'])
                if len(self.calls) == 1:
                    from film_share.cas_client import CasError
                    raise CasError('rejected')

        resource = self.resources.save({
            'title': '来源回退', 'year': 2026, 'season': 1,
            'description': '全2集 更新至2集',
            'source_links': [
                {'drive': 'baidu', 'url': 'https://pan.baidu.com/s/first', 'episodes': '1'},
                {'drive': 'baidu', 'url': 'https://pan.baidu.com/s/second', 'episodes': '1'},
            ],
            'baidu_url': 'https://pan.baidu.com/s/first', 'baidu_folder': '',
            'quark_url': '', 'quark_folder': '', 'baidu_save_path': '/影视/来源回退',
        })
        client = FallbackClient()
        result = self.resources.submit(
            resource['id'], {'baidu_account': 'b', 'baidu_save_path': '/影视'},
            [{'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True}],
            self.store, client, service='fictional-service')
        report = result['results'][0]
        self.assertEqual(report['status'], 'submitted')
        self.assertEqual(report['source_url'], 'https://pan.baidu.com/s/second')
        self.assertEqual([item['status'] for item in report['source_results']], ['failed', 'submitted'])
        self.assertEqual(client.calls, ['https://pan.baidu.com/s/first', 'https://pan.baidu.com/s/second'])

    def test_missing_source_folder_uses_configured_save_path(self):
        result = self.submit(self.resource(quark_folder=''))
        self.assertEqual(result['results'][0]['status'], 'submitted')
        tasks = self.engine.writes[0][1]['tasklist']
        self.assertEqual(tasks[0]['savepath'], '/影视')

    def test_ongoing_registers_schedule_and_immediately_runs_only_that_task(self):
        result = self.submit(self.resource(description='连载中 共24集 更新至8集'))
        self.assertEqual(result['results'][0]['status'], 'submitted')
        self.assertTrue(result['results'][0]['scheduled'])
        self.assertEqual([path for path, _ in self.engine.writes], ['/api/add_task', '/run_script_now'])
        self.assertEqual(len(self.engine.tasks), 1)
        self.assertEqual(self.engine.writes[1][1]['tasklist'], self.engine.tasks)

    def test_start_episode_survives_save_and_filters_each_source_independently(self):
        sources = [
            {'drive': 'quark', 'url': 'https://pan.quark.cn/s/first', 'start_episode': 12},
            {'drive': 'quark', 'url': 'https://pan.quark.cn/s/second', 'start_episode': 20},
        ]
        resource = self.resource(description='连载中 更新至13集', source_links=sources, quark_save_path='/影视/示例')
        reopened = self.resources.get(resource['id'])
        self.assertEqual([s['start_episode'] for s in reopened['source_links']], [12, 20])
        plan = self.resources.plan(resource['id'], self.settings, self.accounts,
                                   saved_episodes={('quark', 'q', '/影视/示例'): {4, 13}})
        tasks = plan['tasks']
        self.assertEqual([t['payload']['shareurl'] for t in tasks], [s['url'] for s in sources])
        for task, start in zip(tasks, (12, 20)):
            match = re.compile(task['payload']['pattern']).search
            for name in (f'S01E{start:03}.mkv', f'第{start}集.mp4', 'EP099.mkv', '100.mp4'):
                with self.subTest(start=start, name=name):
                    self.assertIsNotNone(match(name))
            for name in (f'S01E{start - 1}.mkv', '第13集.mp4', 'S02E99.mkv', 'EP99预告.mp4'):
                with self.subTest(start=start, name=name):
                    self.assertIsNone(match(name))

    def test_confirmed_directory_and_its_saved_episodes_apply_to_scheduled_task(self):
        resource = self.resource(description='连载中 共30集', quark_save_path='/初选目录',
                                 source_links=[{'drive': 'quark', 'url': 'https://pan.quark.cn/s/first',
                                                'start_episode': 12}])
        actual = Folder(Drive.QUARK, 'q', 'confirmed', '已确认目录', '/已确认目录')
        result = self.submit(resource, confirmed=[actual], folders=[actual],
                             saved_episodes={('quark', 'q', actual.path): {13},
                                             ('quark', 'q', '/初选目录'): {14}})
        self.assertTrue(result['submitted'])
        task, = self.engine.tasks
        self.assertEqual(task['savepath'], actual.path)
        self.assertEqual(self.engine.writes[-1][1]['tasklist'], [task])
        # The engine saves an entire new subdirectory if this expression matches it.
        self.assertIsNone(re.search(task['update_subdir'], 'Season 1'))
        match = re.compile(task['pattern']).search
        self.assertIsNone(match('S01E11.mp4'))
        self.assertIsNotNone(match('S01E12.mp4'))
        self.assertIsNone(match('S01E13.mp4'))
        self.assertIsNotNone(match('S01E14.mp4'))

    def test_editing_start_after_submission_requires_review_without_repeating_writes(self):
        source = {'drive': 'quark', 'url': 'https://pan.quark.cn/s/first', 'start_episode': 12}
        resource = self.resource(description='连载中', source_links=[source])
        first = self.submit(resource)
        self.assertEqual(first['results'][0]['status'], 'submitted')
        self.assertEqual(len(self.engine.writes), 2)

        unchanged = self.resource(id=resource['id'], description='连载中', source_links=[source])
        self.assertEqual(self.submit(unchanged)['results'][0]['status'], 'submitted')
        self.assertEqual(len(self.engine.writes), 2)

        changed = self.resource(id=resource['id'], description='连载中',
                                source_links=[dict(source, start_episode=20)])
        self.assertEqual(self.submit(changed)['results'][0]['status'], 'review')
        self.assertEqual(len(self.engine.writes), 2)

    def test_replaced_source_with_conflicting_linked_task_stays_blocked_in_preview(self):
        source = {'drive': 'quark', 'url': 'https://pan.quark.cn/s/new', 'start_episode': 12}
        resource = self.resource(description='连载中', source_links=[source])
        linked = {'drive': 'quark', 'source_url': 'https://pan.quark.cn/s/previous', 'needs_review': True,
                  'review_reason': 'start_episode_mismatch', 'match_reason': 'confirmed', 'start_episode': 3}
        plan = self.resources.plan(resource['id'], self.settings, self.accounts, linked_tasks=[linked])
        self.assertEqual(plan['tasks'], [])
        self.assertEqual(plan['existing'], [linked])
        self.assertIn('起始集数', plan['blocked'][0]['reason'])

    def test_omitted_start_keeps_legacy_range_and_empty_filter_behavior(self):
        legacy = {'drive': 'quark', 'url': 'https://pan.quark.cn/s/old', 'episodes': '2,4-5'}
        unrestricted = {'drive': 'quark', 'url': 'https://pan.quark.cn/s/all', 'episodes': ''}
        resource = self.resource(source_links=[legacy, unrestricted])
        edited = self.resource(id=resource['id'], source_links=self.resources.get(resource['id'])['source_links'])
        tasks = self.resources.plan(edited['id'], self.settings, self.accounts)['tasks']
        legacy_match = re.compile(tasks[0]['payload']['pattern']).search
        self.assertIsNotNone(legacy_match('S01E04.mkv'))
        self.assertIsNone(legacy_match('S01E03.mkv'))
        self.assertIsNone(legacy_match('S01E06.mkv'))
        self.assertIsNotNone(re.search(tasks[1]['payload']['pattern'], 'S01E01.mkv'))

    def test_start_episode_validation_and_upper_boundary(self):
        source = {'drive': 'baidu', 'url': 'https://pan.baidu.com/s/first'}
        for invalid in (True, 0, -1, 1.5, '1-12', MAX_EPISODES + 1):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.resource(source_links=[dict(source, start_episode=invalid)])
        self.assertEqual(self.resources.list()['total'], 0)
        resource = self.resource(source_links=[dict(source, start_episode=MAX_EPISODES)])
        task, = self.resources.plan(resource['id'], self.settings, self.accounts)['tasks']
        match = re.compile(task['payload']['pattern']).search
        self.assertIsNotNone(match(f'EP{MAX_EPISODES}.mkv'))
        self.assertIsNone(match(f'EP{MAX_EPISODES - 1}.mkv'))
        cleared = self.resource(id=resource['id'], source_links=[dict(source, start_episode=None)])
        task, = self.resources.plan(cleared['id'], self.settings, self.accounts)['tasks']
        self.assertIsNotNone(re.search(task['payload']['pattern'], 'EP01.mkv'))

    def test_unknown_run_is_durable_and_editing_source_or_folder_cannot_resubmit(self):
        self.engine.failure = '/run_script_now'
        resource = self.resource()
        first = self.submit(resource)
        self.assertEqual(first['results'][0]['status'], 'unknown')
        changed = self.resource(id=resource['id'], quark_url='https://pan.quark.cn/s/replacement', quark_folder='另一个原名')
        self.assertEqual(self.submit(changed)['results'][0]['status'], 'unknown')
        self.assertEqual(len(self.engine.writes), 1)

    def test_unknown_remote_result_with_local_projection_failure_is_still_unknown(self):
        self.engine.failure = '/run_script_now'
        resource = self.resource()
        with patch.object(self.store, 'update_resource_submission', side_effect=sqlite3.OperationalError('fixture')):
            result = self.submit(resource)
        self.assertEqual(result['results'][0]['status'], 'unknown')
        self.assertEqual(len(self.engine.writes), 1)

    def test_unknown_schedule_write_does_not_attempt_run_or_add_again(self):
        self.engine.failure = '/api/add_task'
        resource = self.resource(description='连载中 更新至8集 共24集')
        self.assertEqual(self.submit(resource)['results'][0]['status'], 'unknown')
        self.assertEqual(self.submit(resource)['results'][0]['status'], 'unknown')
        self.assertEqual([path for path, _ in self.engine.writes], ['/api/add_task'])

    def test_current_duplicate_or_disabled_account_blocks_before_any_write(self):
        resource = self.resource()
        for accounts in ([{'name': 'q', 'drive_type': 'quark', 'enabled': False}],
                         [{'name': 'q', 'drive_type': 'baidu', 'enabled': True}],
                         [{'name': 'q', 'drive_type': 'quark'}, {'name': 'q', 'drive_type': 'baidu'}]):
            self.engine.accounts = accounts
            result = self.submit(resource)
            self.assertEqual(result['results'][0]['status'], 'blocked')
        self.assertEqual(self.engine.writes, [])

    def test_one_drive_can_submit_while_other_account_is_unavailable(self):
        self.engine.accounts = [a for a in self.engine.accounts if a['name'] == 'q']
        result = self.submit(self.resource(baidu_url='https://pan.baidu.com/s/fictional', baidu_folder='百度原名'))
        self.assertEqual({r['drive']: r['status'] for r in result['results']}, {'baidu': 'blocked', 'quark': 'submitted'})
        self.assertTrue(result['submitted'])
        self.assertFalse(result['completion_verified'])
        self.assertEqual(len(self.engine.writes), 1)

    def test_exact_confirmed_library_identity_prevents_duplicate_transfer(self):
        resource = self.resource()
        folder = Folder(Drive.QUARK, 'q', 'existing', '另一文件夹原名', '/老仓库/另一文件夹原名')
        result = self.submit(resource, folders=[folder], confirmed=[folder])
        self.assertEqual(result['results'][0]['status'], 'existing')
        self.assertFalse(result['submitted'])
        self.assertEqual(self.engine.writes, [])

    def test_unconfirmed_matching_folder_requires_confirmation(self):
        folder = Folder(Drive.QUARK, 'q', 'candidate', '示例剧2026', '/老仓库/示例剧2026')
        result = self.submit(self.resource(), folders=[folder])
        self.assertEqual(result['results'][0]['status'], 'review')
        self.assertEqual(self.engine.writes, [])

    def test_conflicting_remote_target_requires_review_instead_of_duplicate(self):
        self.engine.tasks = [{'taskname': 'existing', 'account_name': 'q',
            'shareurl': 'https://pan.quark.cn/s/other', 'savepath': '/影视/示-例-据（原名）'}]
        result = self.submit(self.resource())
        self.assertEqual(result['results'][0]['status'], 'review')
        self.assertEqual(self.engine.writes, [])

    def test_compatible_existing_watch_is_reused_without_second_run(self):
        self.engine.tasks = [{'taskname': 'previous', 'account_name': 'q',
            'shareurl': 'https://pan.quark.cn/s/fictional?pwd=1234', 'savepath': '/影视/示-例-据（原名）',
            'pattern': '.*', 'replace': '', 'update_subdir': '.*', 'update_subdir_resave_mode': False}]
        result = self.submit(self.resource(description='连载中 共24集 更新至8集'))
        self.assertEqual(result['results'][0]['status'], 'submitted')
        self.assertTrue(result['results'][0]['scheduled'])
        self.assertEqual(self.engine.writes, [])

    def test_compatible_existing_watch_with_local_projection_failure_is_unknown(self):
        self.engine.tasks = [{'taskname': 'previous', 'account_name': 'q',
            'shareurl': 'https://pan.quark.cn/s/fictional?pwd=1234', 'savepath': '/影视/示-例-据（原名）',
            'pattern': '.*', 'replace': '', 'update_subdir': '.*', 'update_subdir_resave_mode': False}]
        resource = self.resource(description='连载中 共24集 更新至8集')
        with patch.object(self.store, 'update_resource_submission', side_effect=sqlite3.OperationalError('fixture')):
            result = self.submit(resource)
        self.assertEqual(result['results'][0]['status'], 'unknown')
        self.assertEqual(self.engine.writes, [])

    def test_duplicate_clicks_across_connections_execute_at_most_once(self):
        resource = self.resource()
        barrier = threading.Barrier(2)
        outputs, errors = [], []
        def run():
            try:
                with Store(self.core_path) as store:
                    barrier.wait(timeout=5)
                    outputs.append(self.resources.submit(resource['id'], self.settings, self.accounts,
                        store, self.engine.client(), service='fictional-service'))
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(len(outputs), 2)
        self.assertEqual(len(self.engine.writes), 1)
        self.assertEqual(self.submit(resource)['results'][0]['status'], 'submitted')

    def test_interrupted_run_preserves_acknowledged_watch_without_repeating_writes(self):
        self.engine.failure = '/run_script_now'
        resource = self.resource(description='连载中 共24集 更新至8集')
        result = self.submit(resource)
        self.assertEqual(result['results'][0]['status'], 'unknown')
        self.assertTrue(result['results'][0]['scheduled'])
        self.assertFalse(result['completion_verified'])
        with Store(self.core_path) as reopened:
            again = self.resources.submit(resource['id'], self.settings, self.accounts,
                reopened, self.engine.client(), service='fictional-service')
        self.assertEqual(again['results'][0]['status'], 'unknown')
        self.assertEqual(len(self.engine.writes), 2)

    def test_filtered_or_paused_remote_watch_does_not_count_as_compatible(self):
        resource = self.resource(description='连载中 共24集 更新至8集')
        base = {'taskname': 'previous', 'account_name': 'q',
            'shareurl': 'https://pan.quark.cn/s/fictional?pwd=1234', 'savepath': '/影视/示-例-据（原名）',
            'pattern': '.*', 'replace': '', 'update_subdir': '.*', 'update_subdir_resave_mode': False}
        for change in ({'runweek': []}, {'enddate': '2020-01-01'}, {'pattern': '1080p'},
                       {'update_subdir_resave_mode': True}, {'shareurl_ban': '失效'},
                       {'startfid': 'episode-8'}, {'ignore_extension': True}):
            self.engine.tasks = [{**base, **change}]
            self.assertEqual(self.submit(resource)['results'][0]['status'], 'review')
        self.assertEqual(self.engine.writes, [])

    def test_unknown_progress_and_unlinked_accounts_never_issue_a_write(self):
        self.assertEqual(self.submit(self.resource(description='资源介绍 1080p'))['results'][0]['status'], 'blocked')
        self.accounts[0]['linked'] = False
        self.assertEqual(self.submit(self.resource())['results'][0]['status'], 'blocked')
        self.assertEqual(self.engine.writes, [])

    def test_local_http_engine_receives_only_requested_task_and_no_persistent_once(self):
        fixture = self.engine
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, body = fixture.transport('GET', self.path.split('?')[0], None)
                self.reply(status, body)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                status, raw = fixture.transport('POST', self.path.split('?')[0], body)
                self.reply(status, raw)

            def reply(self, status, raw):
                self.send_response(status)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = CasClient(f'http://127.0.0.1:{server.server_port}', 'fictional-token')
            resource = self.resource()
            result = self.resources.submit(resource['id'], self.settings, self.accounts,
                self.store, client, service='http-service')
            self.assertEqual(result['results'][0]['status'], 'submitted')
            self.assertEqual(self.engine.tasks, [])
            self.assertEqual(self.engine.writes[0][0], '/run_script_now')
            self.assertEqual(self.engine.writes[0][1]['tasklist'][0]['account_name'], 'q')
            self.assertFalse(result['completion_verified'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
