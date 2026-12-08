import copy
import os
import threading
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

from flask import Flask

from film_share.cas_client import CasClient
from film_share.followup import LEGACY_EMPTY_SOURCE
from film_share.registration_run_guard import RegistrationRunUnverified, registration_run_scope
from integrations import cas_admin_bridge as bridge
from tests import test_registration_tasks as fixtures


class RegistrationScheduleTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RegistrationTaskTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.app = self.fixture.app
        self.service = self.app.service_id()
        self.payload = {**self.fixture.payload, 'season': 1,
                        'source_links': self.fixture.payload['source_links'][:1]}
        env = patch.dict(os.environ, BINDING_REGISTRATION_DB=str(self.app.web_path),
                         BINDING_REGISTRATION_SERVICE=self.service)
        env.start()
        self.addCleanup(env.stop)
        native = Flask(__name__)
        self.persist_config = Mock(side_effect=self.persist)
        bridge.register_routes(native, {'is_login': lambda: True, '_config_lock': threading.RLock(),
            '_reload_config_data': lambda: self.fixture.config, '_save_config_to_db': self.persist_config})
        self.http = native.test_client()
        self.route = '/api/binding/admin/config'

    def persist(self, data):
        self.fixture.config = copy.deepcopy(data)
        return True

    def edit(self, **changes):
        public = self.http.get(self.route).get_json()['data']
        rows = public['config']['tasklist']
        rows[0].update(changes)
        return self.http.post(self.route, json={'revision': public['revision'], 'patch': {'tasklist': rows}})

    def scope(self):
        config = self.fixture.config
        return registration_run_scope(config['tasklist'][0], config, read_live=lambda: config)

    def test_editing_schedule_keeps_the_link_while_changing_a_filter_blocks_it(self):
        saved = self.app.save_resource(self.payload)
        for weekdays in ([1], [], [2, 6]):
            response = self.edit(runweek=weekdays, enddate='2030-07-01')
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(self.scope()['resource']['id'], saved['id'])
            linked = self.app.resource_list()['items'][0]['transfer_tasks']
            self.assertEqual((len(linked['tasks']), linked['stale_count']), (1, 0))
        self.assertEqual(self.edit(runweek=[3], pattern='4K').status_code, 200)
        with self.assertRaises(RegistrationRunUnverified):
            self.scope()

    def test_failed_or_unconfirmed_engine_save_keeps_the_original_task_runnable(self):
        saved = self.app.save_resource(self.payload)
        for reply in (False, True):
            self.persist_config.side_effect = None
            self.persist_config.return_value = reply
            self.assertEqual(self.edit(runweek=[3]).status_code, 502)
            self.assertEqual(self.scope()['resource']['id'], saved['id'])
        self.persist_config.side_effect = self.persist
        self.assertEqual(self.edit(runweek=[3]).status_code, 200)
        self.assertEqual(self.scope()['resource']['id'], saved['id'])

    def test_initial_scan_releases_new_tasks_without_changing_weekday_pauses(self):
        self.app.remote.sync(self.service, 'baidu', 'B')
        result = self.app.save_resource(self.payload)
        self.assertIn('首次完整同步', result['registration_tasks']['items'][0]['reason'])
        self.assertNotIn('runweek', self.fixture.config['tasklist'][0])
        self.assertTrue(self.scope()['waiting_initial_scan'])
        self.assertEqual(self.edit(runweek=[]).status_code, 200)
        fake = Mock()
        fake.read_data.return_value = self.fixture.config
        fake.read_directory.return_value = {'complete': True, 'folders': []}
        for _ in range(4):
            if not self.app.remote.process_next(self.service, fake):
                break
        self.assertFalse(self.scope()['waiting_initial_scan'])
        self.assertEqual(self.fixture.config['tasklist'][0]['runweek'], [])
        with closing(self.app.resources.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM registration_initial_scans').fetchone()[0], 0)

    def test_source_cycle_restores_only_proven_generated_pause_and_preserves_weekday_pause(self):
        self.app.save_resource(self.payload)
        self.assertEqual(self.edit(runweek=[]).status_code, 200)
        client = CasClient('http://fixture.invalid', 'fixture', self.fixture.transport)
        self.app.registration_sync.client_factory = lambda *_: client
        current = self.fixture.config['tasklist'][0]
        current['shareurl_ban'] = LEGACY_EMPTY_SOURCE
        valid = {'state': 'available', 'complete': True, 'labels': ['正式片名'],
                 'files': [{'name': '正式片名第3集.mp4', 'path': '正式片名第3集.mp4', 'size': 100}]}
        for marker, snapshot, expected in (
                (LEGACY_EMPTY_SOURCE, {**valid, 'complete': False}, LEGACY_EMPTY_SOURCE),
                (LEGACY_EMPTY_SOURCE, {**valid, 'files': []}, LEGACY_EMPTY_SOURCE),
                ('管理员暂停', valid, '管理员暂停'),
                (LEGACY_EMPTY_SOURCE, valid, None)):
            self.fixture.config['tasklist'][0]['shareurl_ban'] = marker
            with closing(self.app.resources.connect()) as db, db:
                db.execute('UPDATE registration_source_sync SET next_check=0')
            with patch.object(client, 'registration_source', return_value=snapshot):
                self.app.registration_sync.cycle()
            current = self.fixture.config['tasklist'][0]
            self.assertEqual(current.get('shareurl_ban'), expected)
            self.assertEqual(current['runweek'], [])

    def test_legacy_watcher_cannot_restore_an_empty_or_unverified_source(self):
        from tests.test_followup import FakeClient
        result = self.app.save_resource(self.payload)
        identifier = result['followups'][0]['id']
        task = self.fixture.config['tasklist'][0]
        task['shareurl_ban'] = LEGACY_EMPTY_SOURCE
        client = FakeClient()
        client.read_data = lambda: self.fixture.config
        client.snapshot.update(account_name='B', drive_type='baidu')
        client.sources[task['shareurl']] = {'state': 'available', 'complete': True, 'files': []}
        self.app.followups.client_factory = lambda *_: client
        self.assertTrue(self.app.followups.check(identifier)['target_checked'])
        self.assertEqual(client.writes, [])
