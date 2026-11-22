"""Submission regressions use fictional accounts and the real SQLite/client boundary."""
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from film_share.cas_client import CasClient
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
        self.assertEqual(tasks[0]['savepath'], '/影视/示-例-据（原名）')
        self.assertEqual(tasks[0]['replace'], '')
        self.assertEqual(tasks[0]['account_name'], 'q')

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

    def test_unknown_run_is_durable_and_editing_source_or_folder_cannot_resubmit(self):
        self.engine.failure = '/run_script_now'
        resource = self.resource()
        first = self.submit(resource)
        self.assertEqual(first['results'][0]['status'], 'unknown')
        changed = self.resource(id=resource['id'], quark_url='https://pan.quark.cn/s/replacement', quark_folder='另一个原名')
        self.assertEqual(self.submit(changed)['results'][0]['status'], 'unknown')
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
