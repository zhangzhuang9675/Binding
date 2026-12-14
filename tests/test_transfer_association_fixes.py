import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from film_share.cas_client import CasError
from film_share.discovery_hub import DiscoveryHub
from film_share.engine_proxy import _public_engine_data
from film_share.models import Drive, TransferRequest, Work
from film_share.resources import Resources
from film_share.store import Store
from film_share.transfer_runs import TransferRunStore
from film_share.web_services import WebApp
from film_share.web_store import WebStore
from film_share.workflow import execute_resource_transfer


class TransferAssociationFixTests(unittest.TestCase):
    def test_link_requires_success_and_full_task_identity(self):
        app = WebApp.__new__(WebApp)
        task = {'taskname': 'old', 'account_name': 'q',
                'shareurl': 'https://pan.quark.cn/s/current', 'savepath': '/影视/作品'}
        app._read_transfer_data = lambda: {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                                           'tasklist': [task]}
        app.transfer_links = Mock()
        app.transfer_links._task_summary.side_effect = lambda raw, index, accounts: {
            'drive': 'quark', 'account': 'q', 'source_url': raw['shareurl'],
            'save_path': raw['savepath']}
        app.transfer_links.task_key.side_effect = lambda raw: 'key-' + raw['taskname']
        app.transfer_links.confirm.return_value = {'task_key': 'key-old'}
        resource = {'id': 1, 'work_key': 'work:' + 'a' * 24,
                    'quark_url': 'https://pan.quark.cn/s/current'}
        for status in ('review', 'blocked', 'unknown', 'failed'):
            self.assertEqual(app._link_submitted_tasks(resource, {'results': [{
                'drive': 'quark', 'account': 'q', 'path': '/影视/作品', 'status': status}]}), [])
        reports = app._link_submitted_tasks(resource, {'results': [{
            'drive': 'quark', 'account': 'q', 'path': '/影视/作品', 'status': 'submitted'}]})
        self.assertEqual(reports[0]['task_key'], 'key-old')
        app.transfer_links.confirm.assert_called_once()

        # A same-account/same-path task for another source is never bound.
        task['shareurl'] = 'https://pan.quark.cn/s/old'
        app.transfer_links.confirm.reset_mock()
        self.assertEqual(app._link_submitted_tasks(resource, {'results': [{
            'drive': 'quark', 'account': 'q', 'path': '/影视/作品', 'status': 'submitted'}]}), [])
        app.transfer_links.confirm.assert_not_called()

    def test_repair_rejects_changed_work_and_resource_version(self):
        app = WebApp.__new__(WebApp)
        app.resources = Mock()
        app.resources.get.return_value = {
            'id': 7, 'work_key': 'work:' + 'b' * 24, 'updated_at': 'v2'}
        app._update_integration_repair = Mock()
        repair = {'id': 4, 'resource_id': 7, 'service': 'svc',
                  'work_key': 'work:' + 'a' * 24,
                  'payload': json.dumps({'resource_version': 'v1', 'expected_drives': ['quark']})}
        app._repair_resource_submit(repair)
        app._update_integration_repair.assert_called_once()
        self.assertEqual(app._update_integration_repair.call_args.args[1], 'needs_review')


class TransferRunRetryFixTests(unittest.TestCase):
    def test_reused_failed_run_without_local_submission_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as temp:
            core_path = str(Path(temp) / 'core.sqlite3')
            web_path = str(Path(temp) / 'web.sqlite3')
            with Store(core_path) as store:
                work_key = 'work:' + 'f' * 24
                store.upsert_work(Work(work_key, '示例', 2026, 1))
                request = TransferRequest(work_key, Drive.QUARK, 'q',
                                          'https://pan.quark.cn/s/source', '/影视/示例')

                class Client:
                    def read_data(self):
                        return {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                                'tasklist': []}

                    def run_tasks(self, tasks):
                        raise AssertionError('a reused failed run must not be replayed implicitly')

                runs = TransferRunStore(web_path)
                from film_share.remote_library import account_fingerprint
                previous = runs.start(
                    service='svc', work_key=work_key, drive='quark', account='q',
                    account_fingerprint=account_fingerprint({'name': 'q', 'drive_type': 'quark', 'enabled': True}), source_url=request.source_url,
                    save_path=request.save_path, mode='once', action='run_tasks')
                runs.finish(previous['id'], 'failed', error_message='来源链接已失效')
                result = execute_resource_transfer(store, Client(), request, 'once',
                                                   service='svc', run_store=runs)
            self.assertEqual(result['status'], 'failed')
            self.assertIn('显式重试', result['reason'])

    def test_explicit_source_failure_is_saved_in_submission_and_run_history(self):
        with tempfile.TemporaryDirectory() as temp:
            core_path = str(Path(temp) / 'core.sqlite3')
            web_path = str(Path(temp) / 'web.sqlite3')
            with Store(core_path) as store:
                work_key = 'work:' + 'e' * 24
                store.upsert_work(Work(work_key, '示例', 2026, 1))
                request = TransferRequest(work_key, Drive.QUARK, 'q',
                                          'https://pan.quark.cn/s/source', '/影视/示例')

                class Client:
                    def read_data(self):
                        return {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                                'tasklist': []}

                    def run_tasks(self, tasks):
                        raise CasError('引擎报告转存失败：来源链接已失效')

                runs = TransferRunStore(web_path)
                result = execute_resource_transfer(store, Client(), request, 'once',
                                                   service='svc', run_store=runs)
                history = runs.list()
                local = store.resource_submission(request, 'svc')
            self.assertEqual(result['status'], 'failed')
            self.assertIn('来源链接已失效', result['reason'])
            self.assertEqual(local['status'], 'failed')
            self.assertEqual(history[0]['status'], 'failed')
            self.assertIn('来源链接已失效', history[0]['error_message'])

    def test_watch_schedule_is_kept_but_immediate_failure_is_visible(self):
        with tempfile.TemporaryDirectory() as temp:
            core_path = str(Path(temp) / 'core.sqlite3')
            web_path = str(Path(temp) / 'web.sqlite3')
            with Store(core_path) as store:
                work_key = 'work:' + 'w' * 24
                store.upsert_work(Work(work_key, '示例', 2026, 1))
                request = TransferRequest(work_key, Drive.QUARK, 'q',
                                          'https://pan.quark.cn/s/watch', '/影视/示例')

                class Client:
                    def read_data(self):
                        return {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                                'tasklist': []}

                    def add_task(self, task):
                        return {'success': True}

                    def run_tasks(self, tasks):
                        raise CasError('来源链接已失效')

                runs = TransferRunStore(web_path)
                result = execute_resource_transfer(store, Client(), request, 'watch',
                                                   service='svc', run_store=runs)
                history = runs.list()
                local = store.resource_submission(request, 'svc')
            self.assertEqual(result['status'], 'submitted')
            self.assertTrue(result['scheduled'])
            self.assertEqual(local['status'], 'submitted')
            self.assertEqual(history[0]['status'], 'failed')
            self.assertIn('来源链接已失效', history[0]['error_message'])

    def test_active_destination_lease_returns_running_without_a_second_remote_write(self):
        with tempfile.TemporaryDirectory() as temp:
            core_path = str(Path(temp) / 'core.sqlite3')
            web_path = str(Path(temp) / 'web.sqlite3')
            with Store(core_path) as store:
                work_key = 'work:' + 'd' * 24
                store.upsert_work(Work(work_key, '示例', 2026, 1))
                request = TransferRequest(work_key, Drive.QUARK, 'q',
                                          'https://pan.quark.cn/s/current', '/影视/示例')
                runs = TransferRunStore(web_path)
                active = runs.start(
                    service='svc', work_key=work_key, drive='quark', account='q',
                    account_fingerprint='fp', source_url='https://pan.quark.cn/s/other',
                    save_path='/影视/示例', mode='once', action='run_once')
                runs.heartbeat(active['id'])

                class Client:
                    def read_data(self):
                        return {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                                'tasklist': []}

                    def run_tasks(self, tasks):
                        raise AssertionError('active destination must not issue a second write')

                result = execute_resource_transfer(store, Client(), request, 'once',
                                                   service='svc', run_store=runs)
            self.assertEqual(result['status'], 'running')
            self.assertIn('已有转存运行', result['reason'])

    def test_failed_retry_uses_new_run_attempt_and_preserves_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            core_path = str(Path(temp) / 'core.sqlite3')
            web_path = str(Path(temp) / 'web.sqlite3')
            with Store(core_path) as store:
                store.upsert_work(Work('work:' + 'a' * 24, '示例', 2026, 1))
                request = TransferRequest('work:' + 'a' * 24, Drive.QUARK, 'q',
                                          'https://pan.quark.cn/s/x', '/影视/示例')
                class Client:
                    def __init__(self):
                        self.calls = 0
                    def read_data(self):
                        return {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                                'tasklist': []}
                    def run_tasks(self, tasks):
                        self.calls += 1
                        if self.calls == 1:
                            raise CasError('rejected')
                client = Client()
                runs = TransferRunStore(web_path)
                first = execute_resource_transfer(store, client, request, 'once',
                                                  service='svc', run_store=runs)
                second = execute_resource_transfer(store, client, request, 'once',
                                                   service='svc', run_store=runs)
                rows = runs.list()
            self.assertEqual(first['status'], 'failed')
            self.assertEqual(second['status'], 'submitted')
            self.assertEqual([row['attempt_no'] for row in rows], [2, 1])
            self.assertEqual([row['status'] for row in rows], ['success', 'failed'])

    def test_stale_queued_run_is_recovered_and_does_not_hold_lease(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / 'web.sqlite3')
            runs = TransferRunStore(path)
            args = dict(service='svc', work_key='work:' + 'a' * 24, drive='quark',
                        account='q', account_fingerprint='fp', source_url='https://pan.quark.cn/s/x',
                        save_path='/影视/x', mode='once', action='run_once')
            first = runs.start(**args)
            db = sqlite3.connect(path)
            try:
                db.execute("UPDATE transfer_runs SET created_at='2000-01-01T00:00:00Z', heartbeat_at=NULL WHERE id=?",
                            (first['id'],))
                db.commit()
            finally:
                db.close()
            self.assertEqual(runs.recover_stale(lease_seconds=120), 1)
            self.assertEqual(runs.get(first['id'])['status'], 'aborted')
            second = runs.start(**args)
            self.assertEqual(second['attempt_no'], 2)

    def test_long_remote_call_renews_transfer_run_lease(self):
        with tempfile.TemporaryDirectory() as temp:
            core_path = str(Path(temp) / 'core.sqlite3')
            web_path = str(Path(temp) / 'web.sqlite3')
            with Store(core_path) as store:
                store.upsert_work(Work('work:' + 'c' * 24, '示例', 2026, 1))
                request = TransferRequest('work:' + 'c' * 24, Drive.QUARK, 'q',
                                          'https://pan.quark.cn/s/x', '/影视/示例')

                class Client:
                    def read_data(self):
                        return {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                                'tasklist': []}

                    def run_tasks(self, tasks):
                        time.sleep(0.08)

                class RecordingRuns(TransferRunStore):
                    def __init__(self, path):
                        super().__init__(path)
                        self.heartbeats = 0

                    def heartbeat(self, run_id):
                        self.heartbeats += 1
                        return super().heartbeat(run_id)

                runs = RecordingRuns(web_path)
                with patch('film_share.workflow._RUN_HEARTBEAT_INTERVAL', 0.01):
                    result = execute_resource_transfer(store, Client(), request, 'once',
                                                       service='svc', run_store=runs)
                self.assertEqual(result['status'], 'submitted')
                self.assertGreaterEqual(runs.heartbeats, 2)


class EngineDataProjectionTests(unittest.TestCase):
    def test_public_data_projection_removes_account_and_push_secrets(self):
        result = _public_engine_data({
            'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True,
                          'cookie': 'COOKIE', 'push_token': 'PUSH', 'password': 'PASS'}],
            'tasklist': [{'taskname': 'x', 'shareurl': 'https://pan.quark.cn/s/x?pwd=secret',
                          'savepath': '/影视/x', 'headers': {'Authorization': 'Bearer secret'}}],
            'api_token': 'ENGINE', 'webui': {'password': 'WEB'},
            'task_plugins_config_default': {'webhook_token': 'HOOK'},
            'config': {'webhook_url': 'https://secret.example/hook'}})
        encoded = json.dumps(result, ensure_ascii=False)
        self.assertNotIn('COOKIE', encoded)
        self.assertNotIn('PUSH', encoded)
        self.assertNotIn('PASS', encoded)
        self.assertNotIn('ENGINE', encoded)
        self.assertNotIn('WEB', encoded)
        self.assertNotIn('HOOK', encoded)
        self.assertNotIn('secret.example', encoded)
        self.assertIn('taskname', encoded)
        self.assertEqual(result['tasklist'][0]['shareurl'], 'https://pan.quark.cn/s/x?pwd=secret')

    def test_public_share_url_drops_unexpected_sensitive_query_parameters(self):
        result = _public_engine_data({'tasklist': [
            {'taskname': 'x',
             'shareurl': 'https://user:pass@pan.quark.cn/s/x?pwd=secret&access_token=private&token=other&from=search'},
            {'taskname': 'malformed-port',
             'shareurl': 'https://user:pass@pan.quark.cn:bad/s/x?pwd=secret'},
        ]})
        self.assertEqual(result['tasklist'][0]['shareurl'],
                         'https://pan.quark.cn/s/x?pwd=secret&from=search')
        self.assertEqual(result['tasklist'][1]['shareurl'], 'https://pan.quark.cn/s/x?pwd=secret')


class DiscoveryCurrentEvidenceTests(unittest.TestCase):
    def test_replaced_source_page_drops_old_registered_association(self):
        with tempfile.TemporaryDirectory() as temp:
            hub = DiscoveryHub(str(Path(temp) / 'web.sqlite3'))
            resources = Resources(hub.path)
            resources.save({'title': '旧作品', 'quark_url': 'https://pan.quark.cn/s/old', 'description': '全2集'})
            source = {'id': 'one', 'name': 'One', 'url': 'https://one.example/', 'kind': 'html', 'enabled': True}
            first = {'items': [{'title': '同一条目', 'url': source['url'] + 'post',
                                'cloud_links': ['https://pan.quark.cn/s/old'], 'cloud_type': 'quark'}]}
            second = {'items': [{'title': '新作品', 'url': source['url'] + 'post',
                                 'cloud_links': ['https://pan.quark.cn/s/new'], 'cloud_type': 'quark'}]}
            with patch('film_share.discovery_hub.resource_discovery.search', side_effect=[first, second]):
                self.assertEqual(hub.search([source], 'x')['items'][0]['status'], 'registered')
                hub._cache.clear()
                current = hub.search([source], 'x')['items'][0]
            self.assertEqual(current['status'], 'new')
            self.assertNotIn('association', current)
            self.assertIn('https://pan.quark.cn/s/old', current['cloud_links'])


if __name__ == '__main__':
    unittest.main()
