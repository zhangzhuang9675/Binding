import copy
import threading
import unittest
from contextlib import closing
from unittest.mock import Mock

from film_share.cas_client import CasClient, CasError
from film_share.incremental_selection import owned_instalments, select_missing_files
from integrations.cas_followup_bridge import task_response
from tests import test_registration_tasks as fixtures


class AutomaticDirectoryTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.RegistrationTaskTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.app = fixture.app
        self.row = self.app.save_resource(fixture.payload)
        self.service = self.app.service_id()
        self.path = '/仓库/正·式片名'
        self.index(self.path)
        self.client = Mock(spec=CasClient)
        self.client.read_data.side_effect = lambda: copy.deepcopy(fixture.config)
        self.client.read_directory.return_value = {'complete': True, 'folders': []}
        self.client.followup_snapshot.side_effect = self.snapshot
        self.client.registration_snapshot.side_effect = self.snapshot
        self.app.owned_sync.client_factory = lambda *_: self.client

        def save(config):
            fixture.config = copy.deepcopy(config)
            return True

        env = {'_config_lock': threading.Lock(), '_reload_config_data': self.client.read_data,
               '_save_config_to_db': save}

        def relocate(data, indices, path, uids):
            def transport(method, url, body):
                result, code = task_response(env, body)
                import json
                return code, json.dumps(result).encode()
            return CasClient('http://fixture.invalid', 'test', transport).relocate_registration_tasks(
                data, indices, path, uids)
        self.relocate = relocate
        self.client.relocate_registration_tasks.side_effect = relocate

    def index(self, path):
        with closing(self.app.resources.connect()) as db, db:
            db.execute('''INSERT INTO remote_folders SELECT service,drive,account,?,?,?,generation,account_fingerprint
                FROM remote_accounts WHERE drive='baidu' ''', (path, path.rsplit('/', 1)[-1], path))

    def snapshot(self, account, path):
        return {'account_name': account, 'drive_type': 'baidu' if account == 'B' else 'quark',
                'complete': True, 'folder_id': path,
                'files': [{'name': '01.mp4', 'path': path + '/01.mp4', 'size': 100}]}

    def test_background_rebinds_primary_and_backup_after_lost_ack_then_reads_inventory(self):
        def lost(*args):
            self.relocate(*args)
            raise CasError('lost acknowledgement')
        self.client.relocate_registration_tasks.side_effect = lost
        self.app.owned_sync.cycle(force=True)
        self.app.owned_sync.cycle(force=True)
        self.app.owned_sync.cycle(force=True)
        self.assertEqual(self.client.relocate_registration_tasks.call_count, 1)
        stored = self.app.resources.get(self.row['id'])
        self.assertEqual(stored['baidu_save_path'], self.path)
        tasks = self.fixture.config['tasklist']
        self.assertEqual([t['savepath'] for t in tasks if t['account_name'] == 'B'], [self.path]*2)
        progress = self.app.owned_sync.project(self.service, [stored], self.client.read_data)
        self.assertEqual(progress[stored['id']]['baidu']['count'], 1)

    def test_two_candidate_directories_leave_all_tasks_in_place(self):
        self.index('/归档/正·式片名')
        self.app.owned_sync.cycle(force=True)
        self.client.relocate_registration_tasks.assert_not_called()

    def test_partial_old_directory_listing_does_not_redirect_tasks(self):
        self.client.read_directory.return_value = {'complete': False, 'folders': []}
        self.app.owned_sync.cycle(force=True)
        self.client.relocate_registration_tasks.assert_not_called()


class NumberedReleaseTests(unittest.TestCase):
    def test_numbered_range_copy_and_incremental_next_episode(self):
        root, wrapper = '/仓库/另名', '【A】🈴【B】🧨22'
        resource = {'title': '示例剧'}
        def file(path):
            return {'name': path.rsplit('/', 1)[-1], 'path': path, 'size': 500}
        source = {'state': 'available', 'complete': True, 'labels': [wrapper], 'files':
                  [file(f'{wrapper}/【1-20】4K/{n:02}.mkv') for n in range(1, 21)]
                  + [file(wrapper + '/21-4K.高码率.mp4'), file(wrapper + '/S01E22 4K.mp4')]}
        stored = {'complete': True, 'files': [file(f'{root}/{n:02}.mp4') for n in range(1, 22)]
                  + [file(root + '/16(1).mp4')]}
        self.assertEqual(len(owned_instalments(resource, stored, root)), 21)
        chosen = select_missing_files(resource, source, stored, root)
        self.assertEqual([r['name'] for r in chosen], ['S01E22 4K.mp4'])
        self.assertEqual(select_missing_files(resource, dict(source, labels=['其他作品', wrapper]), stored, root), [])
        stored['files'].append(file(root + '/' + chosen[0]['name']))
        self.assertEqual(select_missing_files(resource, source, stored, root), [])
        self.assertEqual(len(owned_instalments(resource, stored, root)), 22)
        source['files'].append(file(wrapper + '/S01E23 4K.mp4'))
        self.assertEqual([r['name'] for r in select_missing_files(resource, source, stored, root)],
                         ['S01E23 4K.mp4'])
