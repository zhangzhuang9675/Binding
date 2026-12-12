import json
import sqlite3
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from film_share.cas_client import CasClient, CasError
from film_share.catalog import work_from_fields
from film_share.models import TransferRequest
from film_share.remote_library import RemoteLibrary
from film_share.store import Store
from film_share.web_services import WebApp


class DirectoryContractTests(unittest.TestCase):
    def test_file_modification_time_uses_drive_units_and_ignores_directories(self):
        for drive, unit in [('baidu', 1), ('quark', 1000)]:
            with self.subTest(drive=drive):
                entries = [{'dir': True, 'fid': 'folder', 'file_name': '目录', 'updated_at': 1800000000 * unit}]
                def transport(method, path, body):
                    if path.endswith('capabilities'):
                        return 404, b'{}'
                    return 200, json.dumps({'success': True, 'data': {'drive_type': drive, 'list': entries}}).encode()
                client = CasClient('http://local', 'fixture', transport)
                entries.extend({'dir': False, 'updated_at': invalid} for invalid in (None, True, -1, 0, 'bad'))
                self.assertIsNone(client.read_directory('account', drive)['latest_file_ms'])
                entries.extend({'dir': False, 'updated_at': secs * unit} for secs in (1700000001, 1700000000))
                self.assertEqual(client.read_directory('account', drive)['latest_file_ms'], 1700000001000)

    def test_native_fid_and_baidu_truncation(self):
        seen = []
        def transport(method, path, body):
            seen.append(path)
            if path.endswith('capabilities'):
                return 404, b'{}'
            return 200, json.dumps({'success': True, 'data': {'drive_type': 'baidu', 'list': [
                {'fid': '/影视' + str(i), 'file_name': '影视' + str(i), 'dir': True} for i in range(200)]}}).encode()
        result = CasClient('http://localhost:5005', 'secret', transport).read_directory('百度', 'baidu', '0')
        self.assertFalse(result['complete'])
        self.assertEqual(len(result['folders']), 200)
        self.assertEqual(parse_qs(urlsplit(seen[-1]).query), {'account_name': ['百度'], 'fid': ['0']})

    def test_wrong_drive_or_malformed_directory_rejected(self):
        for data in ({'drive_type': 'baidu', 'list': []}, {'drive_type': 'quark', 'list': [None]}):
            def transport(method, path, body):
                return (404, b'{}') if path.endswith('capabilities') else (200, json.dumps({'success': True, 'data': data}).encode())
            with self.subTest(data=data), self.assertRaises(CasError):
                CasClient('http://localhost:5005', 'secret', transport).read_directory('q', 'quark', '0')


class FakeClient:
    accounts = [{'name': '百度', 'drive_type': 'baidu', 'cookie': 'PRIVATE'}, {'name': '夸克', 'drive_type': 'quark'}]
    def __init__(self):
        self.tree = {'0': [{'fid': '1', 'name': '示-例-剧'}], '1': [{'fid': '2', 'name': '第一季'}], '2': []}
        self.fail = False
        self.complete = True
    def read_data(self):
        return {'accounts': self.accounts, 'tasklist': [{'taskname': '更新', 'account_name': '夸克', 'savepath': '/影视', 'cookie': 'PRIVATE', 'shareurl': 'PRIVATE'}]}
    def read_directory(self, account, drive, fid):
        if self.fail:
            raise CasError('PRIVATE')
        return {'folders': self.tree.get(fid, []), 'complete': self.complete}


class RemoteLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.apps = []
        self.app = self.new_app()
        self.app.save_settings({'cas_base_url': 'http://localhost:5005', 'cas_token': 'secret'})
        self.client = FakeClient()
    def tearDown(self):
        for app in self.apps:
            app.remote.stop()
            app.deliveries.close()
        self.temp.cleanup()
    def new_app(self):
        app = WebApp(self.temp.name)
        self.apps.append(app)
        return app

    def test_legacy_remote_schema_gets_identity_columns(self):
        path = f'{self.temp.name}/legacy-web.sqlite3'
        with sqlite3.connect(path) as db:
            db.executescript('''
                CREATE TABLE remote_accounts (
                    service TEXT, drive TEXT, account TEXT, enabled INTEGER, present INTEGER,
                    linked INTEGER, status TEXT, generation INTEGER DEFAULT 0, issue TEXT DEFAULT '',
                    last_sync TEXT, scanned INTEGER DEFAULT 0, accessible INTEGER DEFAULT 0,
                    PRIMARY KEY(service,drive,account));
                CREATE TABLE remote_folders (
                    service TEXT, drive TEXT, account TEXT, fid TEXT, name TEXT, path TEXT, generation INTEGER,
                    PRIMARY KEY(service,drive,account,fid));
            ''')
        db.close()
        library = RemoteLibrary(path, lambda: ('http://localhost:5005', 'secret'))
        library.stop()
        with sqlite3.connect(path) as db:
            for table in ('remote_accounts', 'remote_folders'):
                columns = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
                self.assertIn('account_fingerprint', columns)
        db.close()

    def test_legacy_remote_queue_gets_recovery_columns(self):
        path = f'{self.temp.name}/legacy-queue.sqlite3'
        with sqlite3.connect(path) as db:
            db.execute('''CREATE TABLE remote_queue (
                service TEXT, drive TEXT, account TEXT, generation INTEGER, fid TEXT, path TEXT,
                depth INTEGER, status TEXT, PRIMARY KEY(service,drive,account,generation,fid))''')
        db.close()
        library = RemoteLibrary(path, lambda: ('http://localhost:5005', 'secret'))
        library.stop()
        with sqlite3.connect(path) as db:
            columns = {row[1] for row in db.execute('PRAGMA table_info(remote_queue)')}
            self.assertTrue({'attempts', 'last_error'} <= columns)
        db.close()

    def connect(self):
        self.app.remote.discover(self.app.service_id(), self.client.read_data())
    def drain(self):
        for _ in range(30):
            if not self.app.remote.process_next(self.app.service_id(), self.client):
                return
        self.fail('scan must terminate')
    def test_recursive_discovery_and_task_whitelist(self):
        self.connect()
        self.drain()
        state = self.app.state()
        self.assertEqual([a['status'] for a in state['remote']['accounts']], ['complete', 'complete'])
        self.assertEqual(state['counts']['folders'], 4)
        self.assertEqual(self.app.inventory('示', 1)['total'], 4)  # Descendants match their full parent path too.
        self.assertNotIn('PRIVATE', str(state))
        self.assertNotIn('secret', str(state))
        work = {'title': '示例剧', 'year': 2026, 'season': 1}
        result = self.app.match(work)
        self.assertEqual(len(result['folders']), 2)
        first = result['folders'][0]
        self.app.match({**work, **first}, confirm=True)
        self.assertEqual(sum(f['confirmed'] for f in self.app.match(work)['folders']), 1)

    def test_dashboard_loads_multiple_confirmed_works_and_transfer_rows(self):
        self.connect()
        self.drain()
        service = self.app.service_id()
        folders = self.app.remote.folders(service)
        selected = [f for f in folders if f.folder_id == '1']
        self.assertEqual(len(selected), 2)
        work_keys = []
        for index, folder in enumerate(selected):
            work = work_from_fields(f'登记作品{index}', 2026, 1)
            work_keys.append(work.key)
            self.app.remote.confirm(service, work.key, folder)
            with Store(self.app.core_path) as core:
                core.upsert_work(work)
                core.upsert_folder(folder)  # An imported copy of the same indexed folder.
                self.assertTrue(core.reserve_transfer(TransferRequest(
                    work.key, folder.drive, folder.account, 'fixture-source', folder.path)))
        with sqlite3.connect(self.app.web_path) as db:
            db.execute('INSERT INTO remote_links VALUES (?,?,?,?,?)',
                       (service, work_keys[0], 'baidu', '百度', 'removed-folder'))
        db.close()

        state = self.app.state()
        self.assertEqual(state['counts'], {'works': 2, 'transfers': 2, 'confirmed': 2, 'folders': 4})
        self.assertEqual([item['work_key'] for item in state['transfers']], work_keys[::-1])
        self.assertTrue(all(item['display_title'] for item in state['transfers']))

    def test_work_time_survives_search_and_rescan_uses_current_files(self):
        original = self.client.read_directory
        times = {('baidu', '2'): 1700000001000, ('quark', '2'): 1700000003000}
        def read_directory(account, drive, fid):
            return {**original(account, drive, fid), 'latest_file_ms': times.get((drive, fid))}
        self.client.read_directory = read_directory
        self.client.tree = {**self.client.tree, '2': [{'fid': '3', 'name': '百度独有'}]}
        self.connect()
        self.drain()
        def checked_time(search=''):
            groups = self.app.inventory_tree(search=search)['groups']
            return {f['work_latest_file_ms'] for g in groups for f in g['folders']}
        self.assertEqual(checked_time(), {1700000003000})
        # Searching a different branch or a folder on just one drive must not
        # hide the newer timestamp in the other drive's copy of the work.
        self.client.tree['2'] = []
        del times['quark', '2']
        self.app.remote.sync(self.app.service_id(), 'quark', '夸克')
        self.drain()
        self.assertEqual(checked_time('百度独有'), {1700000001000})
        times['quark', '2'] = 1700000005000
        self.app.remote.sync(self.app.service_id(), 'quark', '夸克')
        self.drain()
        self.assertEqual(checked_time('百度独有'), {1700000005000})
        times.clear()
        self.app.remote.sync(self.app.service_id())
        self.drain()
        self.assertEqual(checked_time(), {None})

    def test_initial_scan_reports_token_as_unverified(self):
        self.connect()
        account = next(item for item in self.app.state()['remote']['accounts'] if item['account'] == '百度')
        self.assertEqual(account['status'], 'queued')
        self.assertEqual(account['health'], 'unknown')

    def test_rescan_keeps_verified_token_health_while_indexing(self):
        self.connect()
        self.drain()
        self.app.remote.sync(self.app.service_id(), 'baidu', '百度')
        account = next(item for item in self.app.state()['remote']['accounts'] if item['account'] == '百度')
        self.assertEqual(account['status'], 'queued')
        self.assertEqual(account['health'], 'healthy')

    def test_account_sync_root_limits_scan_to_selected_directory(self):
        data = self.client.read_data()
        data['accounts'] = [dict(account) for account in data['accounts']]
        data['accounts'][0].update({'sync_root_fid': '1', 'sync_root_path': '/指定目录'})
        self.client.accounts = data['accounts']
        self.connect()
        service = self.app.service_id()
        with sqlite3.connect(self.app.web_path) as db:
            queued = db.execute(
                'SELECT fid,path FROM remote_queue WHERE service=? AND drive=? AND account=?',
                (service, 'baidu', '百度')).fetchone()
        db.close()
        self.assertEqual(queued, ('1', '/指定目录'))
        self.drain()
        folders = self.app.remote.folders(service)
        self.assertTrue(any(folder.path.startswith('/指定目录/') for folder in folders if folder.account == '百度'))
        self.assertFalse(any(folder.path == '/指定目录' for folder in folders if folder.account == '百度'))
        self.assertFalse(any(folder.path == '/示-例-剧' for folder in folders if folder.account == '百度'))

    def test_changed_sync_root_requeues_scan_from_new_directory(self):
        self.connect()
        self.drain()
        service = self.app.service_id()
        data = self.client.read_data()
        data['accounts'] = [dict(account) for account in data['accounts']]
        data['accounts'][0].update({'sync_root_fid': '1', 'sync_root_path': '/指定目录'})
        self.client.accounts = data['accounts']

        self.app.remote.discover(service, data)
        with sqlite3.connect(self.app.web_path) as db:
            queued = db.execute(
                'SELECT fid,path,status FROM remote_queue WHERE service=? AND drive=? AND account=?',
                (service, 'baidu', '百度')).fetchone()
        db.close()
        self.assertEqual(queued, ('1', '/指定目录', 'pending'))
        self.assertEqual(next(item for item in self.app.state()['remote']['accounts'] if item['account'] == '百度')['status'], 'queued')

        # A root change must hide the previous root immediately.  The worker
        # still keeps that historical cache so a partial rescan can preserve
        # useful results, but other matching and association flows must not
        # read folders outside the current account scope.
        baidu = [folder for folder in self.app.remote.folders(service) if folder.account == '百度']
        self.assertEqual(baidu, [])
        baidu_state = next(item for item in self.app.state()['remote']['accounts'] if item['account'] == '百度')
        self.assertEqual(baidu_state['folders'], 0)

        self.drain()
        folders = self.app.remote.folders(service)
        self.assertTrue(any(folder.path.startswith('/指定目录/') for folder in folders if folder.account == '百度'))
        self.assertFalse(any(folder.path == '/示-例-剧' for folder in folders if folder.account == '百度'))

    def test_unlink_service_switch_and_failed_rescan_preserve_history(self):
        self.connect(); self.drain()
        self.app.remote.sync(self.app.service_id(), 'baidu', '百度')
        self.client.fail = True
        self.drain()
        self.assertEqual(self.app.inventory()['total'], 4)
        failed_account = self.app.state()['remote']['accounts'][0]
        self.assertEqual(failed_account['status'], 'partial')
        self.assertEqual(failed_account['health'], 'degraded')
        self.app.remote.link(self.app.service_id(), 'baidu', '百度', False)
        self.assertEqual(self.app.inventory()['total'], 2)
        self.app.save_settings({'cas_base_url': 'http://localhost:5006'})
        self.assertEqual(self.app.inventory()['total'], 0)
        self.assertEqual(self.app.state()['remote']['accounts'], [])

    def test_unexpected_scan_error_is_failed_and_never_left_running(self):
        self.connect()
        self.client.read_directory = lambda *args: (_ for _ in ()).throw(RuntimeError('PRIVATE FAILURE'))

        self.assertTrue(self.app.remote.process_next(self.app.service_id(), self.client))

        state = next(row for row in self.app.state()['remote']['accounts'] if row['account'] == '百度')
        self.assertEqual(state['status'], 'partial')
        self.assertEqual(state['failed'], 1)
        self.assertTrue(state['retryable'])
        self.assertNotIn('PRIVATE FAILURE', repr(state))
        service = self.app.service_id()
        with sqlite3.connect(self.app.web_path) as db:
            row = db.execute('SELECT status,last_error FROM remote_queue WHERE service=? AND drive=? AND account=?',
                             (service, 'baidu', '百度')).fetchone()
        db.close()
        self.assertEqual(row[0], 'failed')
        self.assertIn('目录读取失败', row[1])
        self.assertNotIn('PRIVATE FAILURE', row[1])

    def test_malformed_scan_response_is_failed_and_never_left_running(self):
        self.connect()
        self.client.read_directory = lambda *args: {'complete': True}

        self.assertTrue(self.app.remote.process_next(self.app.service_id(), self.client))

        state = next(row for row in self.app.state()['remote']['accounts'] if row['account'] == '百度')
        self.assertEqual(state['status'], 'partial')
        self.assertEqual(state['failed'], 1)
        service = self.app.service_id()
        with sqlite3.connect(self.app.web_path) as db:
            row = db.execute('SELECT status,last_error FROM remote_queue WHERE service=? AND drive=? AND account=?',
                             (service, 'baidu', '百度')).fetchone()
        db.close()
        self.assertEqual(row[0], 'failed')
        self.assertIn('目录读取失败', row[1])

    def test_halted_scan_requeues_current_directory_without_running_leak(self):
        self.connect()
        original = self.client.read_directory
        def halt_after_read(*args):
            result = original(*args)
            self.app.remote.halt.set()
            return result
        self.client.read_directory = halt_after_read

        self.assertTrue(self.app.remote.process_next(self.app.service_id(), self.client))

        state = next(row for row in self.app.state()['remote']['accounts'] if row['account'] == '百度')
        self.assertEqual(state['status'], 'queued')
        service = self.app.service_id()
        with sqlite3.connect(self.app.web_path) as db:
            row = db.execute('SELECT status FROM remote_queue WHERE service=? AND drive=? AND account=? AND fid=?',
                             (service, 'baidu', '百度', '0')).fetchone()
        db.close()
        self.assertEqual(row[0], 'pending')
        self.app.remote.halt.clear()

    def test_retry_failed_requeues_only_failed_directory(self):
        self.connect()
        self.client.read_directory = lambda *args: (_ for _ in ()).throw(RuntimeError('PRIVATE FAILURE'))
        self.app.remote.process_next(self.app.service_id(), self.client)
        service = self.app.service_id()

        result = self.app.remote.retry_failed(service, 'baidu', '百度')

        self.assertEqual(result, {'queued': 1})
        with sqlite3.connect(self.app.web_path) as db:
            rows = db.execute('SELECT fid,status FROM remote_queue WHERE service=? AND drive=? AND account=?',
                              (service, 'baidu', '百度')).fetchall()
        db.close()
        self.assertEqual(rows, [('0', 'pending')])
    def test_reopen_resumes_queue_and_full_rescan_removes_stale(self):
        self.connect()
        self.app.remote.process_next(self.app.service_id(), self.client)
        self.app = self.new_app()
        self.drain()
        self.client.tree = {'0': []}
        self.app.remote.sync(self.app.service_id())
        self.drain()
        self.assertEqual(self.app.inventory()['total'], 0)
    def test_duplicate_accounts_are_not_scanned(self):
        data = self.client.read_data()
        data['accounts'] = [{'name': 'same', 'drive_type': drive} for drive in ('baidu', 'quark')]
        self.app.remote.discover(self.app.service_id(), data)
        self.assertFalse(self.app.remote.process_next(self.app.service_id(), self.client))
        self.assertTrue(all(not a['enabled'] for a in self.app.state()['remote']['accounts']))
    def test_cancel_discards_inflight_results(self):
        self.connect()
        original = self.client.read_directory
        def cancel(*args):
            self.app.remote.cancel(self.app.service_id())
            return original(*args)
        self.client.read_directory = cancel
        self.app.remote.process_next(self.app.service_id(), self.client)
        self.assertEqual(self.app.inventory()['total'], 0)

    def test_service_switch_during_request_can_resume_original_queue(self):
        self.connect()
        original = self.client.read_directory
        def switch(*args):
            self.app.save_settings({'cas_base_url': 'http://localhost:5006'})
            return original(*args)
        self.client.read_directory = switch
        old_service = self.app.service_id()
        self.app.remote.process_next(old_service, self.client)
        self.assertEqual(self.app.inventory()['total'], 0)
        self.app.save_settings({'cas_base_url': 'http://localhost:5005'})
        self.client.read_directory = original
        self.connect(); self.drain()
        self.assertTrue(all(a['status'] == 'complete' for a in self.app.state()['remote']['accounts']))

    def test_refresh_discovery_does_not_restart_active_or_complete_scan(self):
        self.connect()
        self.app.remote.process_next(self.app.service_id(), self.client)
        self.connect()
        self.assertEqual(self.app.state()['remote']['accounts'][0]['scanned'], 1)
        self.drain(); self.connect()
        self.assertFalse(self.app.state()['remote']['active'])

    def test_account_identity_change_invalidates_old_index_and_associations(self):
        self.connect(); self.drain()
        service = self.app.service_id()
        folder = next(item for item in self.app.match({'title': '示例剧'})['folders']
                      if item['drive'] == 'baidu')
        work = {'work_key': 'demo-work', 'title': '示例剧', 'year': 2026, 'season': 1, **folder}
        self.app.match(work, confirm=True)
        self.assertTrue(any(item.account == '百度' for item in self.app.remote.folders(service)))

        data = self.client.read_data()
        data['accounts'] = [dict(account) for account in data['accounts']]
        data['accounts'][0]['cookie'] = 'CHANGED'
        self.client.accounts = data['accounts']
        self.app.remote.discover(service, data)

        account = next(item for item in self.app.state()['remote']['accounts'] if item['account'] == '百度')
        self.assertEqual(account['status'], 'queued')
        self.assertFalse(account['accessible'])
        self.assertEqual(account['folders'], 0)
        self.assertNotIn('account_fingerprint', str(self.app.state()))
        self.assertFalse(any(item.account == '百度' for item in self.app.remote.folders(service)))
        self.assertEqual(self.app.remote.folders(service, work['work_key']), [])
        with __import__('film_share.web_store', fromlist=['WebStore']).WebStore(self.app.web_path) as store:
            self.assertEqual(store.db.execute(
                'SELECT count(*) FROM remote_links WHERE service=? AND drive=? AND account=?',
                (service, 'baidu', '百度')).fetchone()[0], 0)
        self.drain()
        account = next(item for item in self.app.state()['remote']['accounts'] if item['account'] == '百度')
        self.assertEqual(account['status'], 'complete')
        self.assertEqual(account['issue'], '')

    def test_worker_rechecks_identity_before_reading_directory(self):
        self.connect()
        self.client.accounts = [dict(account) for account in self.client.accounts]
        self.client.accounts[0]['cookie'] = 'CHANGED'
        calls = []
        original = self.client.read_directory
        def read_directory(*args):
            calls.append(args)
            return original(*args)
        self.client.read_directory = read_directory

        self.assertTrue(self.app.remote.process_next(self.app.service_id(), self.client))
        self.assertEqual(calls, [])
        account = next(item for item in self.app.state()['remote']['accounts'] if item['account'] == '百度')
        self.assertEqual(account['status'], 'queued')
        self.assertEqual(account['folders'], 0)

    def test_refresh_keeps_incomplete_warning_and_historical_cache(self):
        self.connect(); self.drain()
        self.client.tree = {'0': [{'fid': 'new', 'name': '新增'}], 'new': []}
        self.app.remote.sync(self.app.service_id(), 'baidu', '百度')
        self.client.complete = False
        self.app.remote.process_next(self.app.service_id(), self.client)
        self.connect()
        self.client.complete = True
        self.drain()
        state = self.app.state()['remote']['accounts'][0]
        self.assertEqual(state['status'], 'partial')
        self.assertTrue(state['issue'])
        self.assertEqual(state['folders'], 3)

    def test_confirmation_cannot_cross_connection_during_request(self):
        from unittest.mock import patch
        self.connect(); self.drain()
        folder = self.app.match({'title': '示例剧'})['folders'][0]
        original = self.app.remote.folders
        def switch(service, work_key=None):
            folders = original(service, work_key)
            self.app.save_settings({'cas_base_url': 'http://localhost:5006'})
            return folders
        with patch.object(self.app.remote, 'folders', side_effect=switch):
            with self.assertRaisesRegex(ValueError, '连接'):
                self.app.match({'title': '示例剧', **folder}, confirm=True)
        with __import__('film_share.web_store', fromlist=['WebStore']).WebStore(self.app.web_path) as store:
            self.assertEqual(store.db.execute('SELECT count(*) FROM remote_links').fetchone()[0], 0)
    def test_cycle_and_truncation_never_report_complete(self):
        self.connect()
        self.client.tree['1'] = [{'fid': '0', 'name': '循环'}]
        self.client.complete = False
        self.drain()
        self.assertTrue(all(a['status'] == 'partial' for a in self.app.state()['remote']['accounts']))

    def test_reserved_auto_name_is_not_selected_as_default(self):
        self.app.remote.discover(self.app.service_id(), {'accounts': [{'name': 'auto', 'drive_type': 'quark'}], 'tasklist': []})
        self.assertFalse(self.app.remote.process_next(self.app.service_id(), self.client))
        self.assertFalse(self.app.state()['remote']['accounts'][0]['enabled'])

