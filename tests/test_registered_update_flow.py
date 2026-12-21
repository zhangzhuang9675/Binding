"""One registered work through managed transfer, owned folders, sender and retirement."""
import copy
import importlib
import io
import json
import os
import sys
import threading
import unittest
from contextlib import ExitStack, closing, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from film_share.cas_client import CasClient
from film_share.sender_agent import run as run_sender
from film_share.sender_transport import AgentInstanceLock
from film_share.web_store import WebStore
from integrations.cas_followup_bridge import task_response


class RegisteredUpdateFlowTests(unittest.TestCase):
    def setUp(self):
        from tests.test_registration_tasks import RegistrationTaskTests
        self.fixture = RegistrationTaskTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = self.fixture.app
        self.folder = '/影视/示例'
        self.drives = {'B': 'baidu', 'Q': 'quark'}
        self.sources = {'main': 'https://pan.baidu.com/s/mockMain',
                        'backup': 'https://pan.baidu.com/s/mockBackup',
                        'quark': 'https://pan.quark.cn/s/mockQuark'}
        self.links = {'B': 'https://pan.baidu.com/s/mockOwned', 'Q': 'https://pan.quark.cn/s/mockOwned'}
        self.published = {'main': {25, 26}, 'backup': {25, 26}, 'quark': {25, 26}}
        self.stored = {account: [self.file(account, 'baseline', n) for n in range(1, 26)]
                       for account in self.drives}
        self.writes = []
        self.sends = []
        self.shares = []
        with WebStore(self.app.web_path) as store, store.db:
            for identifier in ('123', '456'):
                store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq',?,?,1)",
                                 (identifier, '模拟群' + identifier))
        self.record = self.app.save_resource({'title': '示例', 'season': 1, 'description': '连载中',
                                              'baidu_save_path': self.folder, 'quark_save_path': self.folder,
                                              'source_links': [{'drive': 'quark' if key == 'quark' else 'baidu',
                                                                'url': value} for key, value in self.sources.items()]})
        self.tasks = {key: next(task for task in self.fixture.config['tasklist'] if task['shareurl'] == value)
                      for key, value in self.sources.items()}

        self.reader = Mock()
        self.reader.read_data.side_effect = lambda: copy.deepcopy(self.fixture.config)
        self.reader.followup_snapshot.side_effect = self.snapshot
        self.reader.registration_snapshot.side_effect = self.snapshot
        self.reader.own_share.side_effect = self.share
        self.reader.registration_source.side_effect = self.publication
        self.app._read_transfer_data = self.reader.read_data
        self.app.owned_sync.client_factory = self.app.own_shares.client_factory = lambda *_: self.reader
        self.app.registration_sync.client_factory = lambda *_: self.reader

    def publication(self, account, url):
        source = next(key for key, value in self.sources.items() if value == url)
        latest = max(self.published[source])
        files = [self.file(account, source, n) for n in self.published[source]]
        return dict(state='available', complete=True, labels=['示例 共27集'], description=f'更新至第{latest}集',
                    files=[dict(name=f['name'], path=f['name'], size=f['size']) for f in files])

    def scan_sources(self):
        # Advance the source-scan schedule without sleeping on its production polling interval.
        with closing(self.app.resources.connect()) as db, db:
            db.execute('UPDATE registration_source_sync SET next_check=0 WHERE resource_id=?', (self.record['id'],))
        self.app.registration_sync.cycle()
        return self.app.resource_list()['items'][0]

    def file(self, account, source, number):
        quality = '4K' if source == 'backup' else '1080p'
        name = f'示例第{number}集.{quality}.mp4'
        return dict(name=name, path=self.folder + '/' + name, fid=f'{account}-{source}-{number}', size=500)

    def source(self, adapter, drive, url):
        source = next(key for key, value in self.sources.items() if value == url)
        account = 'B' if drive == 'baidu' else 'Q'
        rows = []
        for number in sorted(self.published[source]):
            f = self.file(account, source, number)
            rows.append(dict(name=f['name'], path=f['name'], size=f['size'],
                             save_fid=str(number), save_token=source))
        return dict(complete=True, state='available', files=rows), source, 'session'

    def snapshot(self, account, path):
        self.assertEqual(path, self.folder)
        return dict(complete=True, account_name=account, drive_type=self.drives[account],
                    folder_id='folder-' + account, files=copy.deepcopy(self.stored[account]))

    def share(self, account, path, **kwargs):
        self.assertEqual(kwargs['expected_folder_id'], 'folder-' + account)
        self.assertTrue(kwargs['require_permanent'])
        self.assertTrue(kwargs['include_files'])
        self.shares.append(account)
        return dict(state='available', owned=True, complete=True, permanent=True, savepath=path,
                    account_name=account, drive_type=self.drives[account], folder_id='folder-' + account,
                    url=self.links[account], files=[{'path': f['name'], 'size': f['size']} for f in self.stored[account]])

    def save(self, account, ids, tokens, directory_id, source, token, **kwargs):
        self.assertEqual(directory_id, 'folder-' + account)
        self.writes.extend((account, source, int(n)) for n in ids)
        rows = [self.file(account, source, int(n)) for n in ids]
        self.stored[account].extend(rows)
        return {'code': 0, 'data': {'_sync': True, 'save_as_top_fids': [f['fid'] for f in rows]}}

    def transfer(self, key):
        vendor = Path(__file__).resolve().parents[1] / 'vendor' / 'cloud-auto-save'
        from integrations import cas_incremental_transfer as transfer
        with ExitStack() as stack:
            stack.enter_context(patch.object(sys, 'path', [str(vendor), *sys.path]))
            engine = importlib.import_module('quark_auto_save')
            stack.enter_context(patch.dict(os.environ, BINDING_REGISTRATION_DB=str(self.app.web_path),
                                          BINDING_REGISTRATION_SERVICE=self.app.service_id()))
            stack.enter_context(patch('film_share.registration_run_guard._live_config',
                                      side_effect=lambda *_: self.reader.read_data()))
            stack.enter_context(patch.object(engine, 'CONFIG_DATA', self.reader.read_data()))
            stack.enter_context(patch.object(engine.Config, 'load_plugins', return_value=({}, {}, {})))
            stack.enter_context(patch.object(engine, 'add_notify'))
            stack.enter_context(patch.object(transfer, '_members', return_value={}))
            stack.enter_context(patch.object(transfer, '_owned', side_effect=lambda a, s: self.snapshot(s['account'], s['path'])))
            stack.enter_context(patch.object(transfer, 'read_transfer_source', side_effect=self.source))
            manager = Mock()
            adapters = {}
            for account, drive in self.drives.items():
                adapter = Mock(DRIVE_TYPE=drive, is_active=True, nickname='fixture')
                adapter.save_file.side_effect = lambda *a, _account=account, **kw: self.save(_account, *a, **kw)
                adapters[account] = adapter
            manager.get_all_adapters.return_value = adapters
            manager.get_adapter_for_task.side_effect = lambda task: adapters[task['account_name']]
            with redirect_stdout(io.StringIO()):
                engine.do_save_multi_drive(manager, [copy.deepcopy(self.tasks[key])])

    def refresh(self):
        self.app.owned_sync.cycle(resource_ids={self.record['id']}, force=True)
        return self.app.update_notifications.process()['queued']

    def send_once(self):
        directory = Path(self.app.web_path).parent
        path = directory / 'sender-test.json'
        path.write_text(json.dumps({'base_url': 'http://fixture.invalid', 'token': 'fixture',
                                    'qq_output_dir': str(directory), 'outbox_path': str(directory / 'out.sqlite3')}),
                        encoding='utf-8')
        client = Mock(timeout=2, base_url='http://fixture.invalid')
        client.recover.side_effect = lambda: self.app.delivery_recover()['recovered']
        client.next_job.side_effect = lambda *a, **kw: self.app.deliveries.claim_next(can_claim=self.app.allow_delivery_job)
        client.finish.side_effect = self.app.delivery_finish
        client.xhs_command.return_value = None
        with patch('film_share.sender_agent.SenderClient', return_value=client), \
             patch('film_share.sender_agent.AgentInstanceLock', side_effect=lambda: AgentInstanceLock(directory/'sender.lock')), \
             patch('film_share.qq_desktop.QQDesktopSender') as qq, \
             patch('film_share.sender_channels.XiaohongshuMonitor'):
            qq.return_value.send.side_effect = lambda job: self.sends.append((job['target_identifier'], job['text']))
            self.assertEqual(run_sender(path, once=True), 0)

    def delete(self):
        def persist(value):
            self.fixture.config = copy.deepcopy(value)
            return True
        bridge = {'_config_lock': threading.Lock(), '_binding_followup_execution_lock': threading.Lock(),
                  'config_data': self.reader.read_data(), '_reload_config_data': self.reader.read_data,
                  '_save_config_to_db': persist}
        def transport(method, path, body):
            if path == '/api/binding/followup/task':
                response, status = task_response(bridge, body)
                return status, json.dumps(response).encode()
            return self.fixture.transport(method, path, body)
        with patch('film_share.web_services.CasClient',
                   return_value=CasClient('http://fixture.invalid', 'fixture', transport)):
            return self.app.delete_resource({'id': self.record['id']})

    def test_dual_drive_release_and_manual_retirement(self):
        notices = self.app.update_notifications
        key = self.record['work_key']
        self.assertEqual(len(self.tasks), 3)
        self.assertIn(key, [row['work_key'] for row in notices.state()['works']])
        notices.configure({'work_key': key, 'enabled': True, 'group_ids': [1], 'baidu_url': '', 'quark_url': ''})
        self.assertEqual(self.refresh(), 0)
        inventories = self.app._registration_inventories(self.app.service_id(), [self.record])[self.record['id']]
        for account, drive in self.drives.items():
            self.assertEqual({n for _, _, n, _ in inventories[drive]['instalments']}, set(range(1, 26)))
        first = self.scan_sources()
        self.assertEqual((first['source_progress']['latest_episode'], first['source_progress']['total_episodes']), (26, 27))
        self.assertIn('更新至第26集', first['source_progress']['description'])
        self.assertFalse(first['lifecycle']['ready_to_delete'])

        self.transfer('backup')
        self.assertEqual(self.writes, [('B', 'main', 26)])
        self.assertEqual(self.refresh(), 0)
        self.assertEqual(self.app.deliveries.list(), [])
        self.transfer('quark')
        self.assertEqual(self.refresh(), 1)
        self.assertEqual(self.shares, ['B', 'Q'])
        self.send_once()
        self.transfer('backup')
        self.transfer('quark')
        self.assertEqual(self.refresh(), 0)
        self.send_once()
        self.assertEqual(self.writes, [('B', 'main', 26), ('Q', 'quark', 26)])
        self.assertEqual(len(self.sends), 1)
        group, message = self.sends[0]
        self.assertEqual(group, '123')
        self.assertIn('26', message)
        for link in self.links.values():
            self.assertIn(link, message)
        sent_id = self.app.deliveries.list()[0]['id']
        self.assertEqual(self.app.deliveries.get(sent_id)['status'], 'sent')

        self.published['backup'].add(27)
        self.published['quark'].add(27)
        self.transfer('backup')
        self.assertEqual(self.refresh(), 0)
        incomplete = self.scan_sources()
        self.assertEqual(incomplete['source_progress']['latest_episode'], 27)
        self.assertFalse(incomplete['lifecycle']['ready_to_delete'])
        self.transfer('quark')
        self.assertEqual(self.refresh(), 1)
        complete = self.app.resource_list()['items'][0]
        self.assertEqual(complete['lifecycle']['status'], 'completed')
        self.assertTrue(complete['lifecycle']['ready_to_delete'])
        self.assertEqual(self.writes[-2:], [('B', 'backup', 27), ('Q', 'quark', 27)])
        pending_id = next(row['id'] for row in self.app.deliveries.list() if row['status'] == 'pending')
        before = copy.deepcopy(self.stored)
        self.assertTrue(self.delete()['deleted'])
        self.assertEqual(self.fixture.config['tasklist'], [])
        self.published['backup'].add(28)
        self.published['quark'].add(28)
        self.transfer('backup')
        self.transfer('quark')
        self.assertEqual(self.refresh(), 0)
        self.send_once()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.stored, before)
        self.assertEqual([len(files) for files in self.stored.values()], [27, 27])
        self.assertEqual(self.app.deliveries.get(pending_id)['status'], 'cancelled')
        self.assertEqual(self.app.deliveries.get(sent_id)['status'], 'sent')
        self.assertEqual(len(notices.state()['batches']), 2)
