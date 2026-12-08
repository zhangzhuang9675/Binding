"""Registration retirement must stop only proven tasks and retain independent work."""
import copy
import json
import tempfile
import threading
import unittest
from contextlib import closing
from unittest.mock import patch

from film_share.cas_client import CasClient, CasError
from film_share.followup import task_key
from film_share.registration_run_guard import RegistrationRunUnverified, _uid, registration_run_scope
from film_share.remote_library import account_fingerprint
from film_share.web_services import WebApp
from film_share.web_store import WebStore
from integrations.cas_admin_bridge import merge_patch, public_state, revision
from integrations.cas_followup_bridge import task_response


class RetirementTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = WebApp(directory.name)
        self.addCleanup(self.app.deliveries.close)
        with WebStore(self.app.web_path) as store:
            store.update({'cas_base_url': 'http://fixture.invalid', 'cas_token': 'fixture'})
        self.service = self.app.service_id()
        self.account = {'name': 'B', 'drive_type': 'baidu', 'enabled': True}
        self.config = {'accounts': [self.account], 'tasklist': []}
        self.engine_lock = threading.Lock()
        self.bridge = {'_config_lock': threading.Lock(), '_binding_followup_execution_lock': self.engine_lock,
                       'config_data': copy.deepcopy(self.config), '_reload_config_data': lambda: copy.deepcopy(self.config),
                       '_save_config_to_db': self.persist}
        self.client = CasClient('http://fixture.invalid', 'fixture', self.transport)
        client = patch('film_share.web_services.CasClient', return_value=self.client)
        client.start()
        self.addCleanup(client.stop)
        self.app.remote.discover(self.service, self.config)
        self.sources = ['https://pan.baidu.com/s/fixture-A', 'https://pan.baidu.com/s/fixture-B']
        self.resource = self.app.resources.save(self.payload(self.sources))

    def payload(self, sources):
        return {'title': '测试作品', 'season': 1, 'description': '连载中', 'baidu_save_path': '/节目',
                'source_links': [{'drive': 'baidu', 'url': source} for source in sources]}

    def task(self, source, *, path='/节目'):
        return {'taskname': '测试作品', 'account_name': 'B', 'shareurl': source, 'savepath': path,
                'task_uid': _uid(self.service, self.resource['work_key'], 'baidu',
                                 account_fingerprint(self.account), source, path)}

    def persist(self, value):
        self.config = copy.deepcopy(value)
        return True

    def transport(self, method, path, body):
        if method == 'GET' and path == '/data':
            response, status = {'success': True, 'data': self.config}, 200
        elif path == '/api/binding/admin/config':
            if method == 'POST':
                self.assertEqual(body['revision'], revision(self.config))
                self.persist(merge_patch(self.config, body['patch']))
            response, status = {'success': True, 'data': public_state({}, self.config)}, 200
        elif method == 'GET' and path == '/api/binding/capabilities':
            response, status = {'success': True, 'data': {'followup_management': True}}, 200
        elif method == 'POST' and path == '/api/binding/followup/task':
            response, status = task_response(self.bridge, body)
        else:
            self.fail(f'Unexpected engine call {method} {path}')
        return status, json.dumps(response).encode()

    def confirm(self, task, resource=None):
        resource = resource or self.resource
        return self.app.transfer_links.confirm(resource['id'], resource['work_key'], task, task_key(task))

    def test_delete_retires_owned_sources_and_preserves_independent_same_source(self):
        first, second = [self.task(source) for source in self.sources]
        other = {**first, 'savepath': '/独立目录', 'task_uid': 'independent'}
        self.config['tasklist'] = [first, other, second]
        self.confirm(first)
        self.confirm(second)
        result = self.app.delete_resource({'id': self.resource['id']})
        self.assertTrue(result['deleted'])
        self.assertEqual(self.config['tasklist'], [other])

    def test_shared_registration_and_copied_uid_are_preserved(self):
        shared, owned = [self.task(source) for source in self.sources]
        duplicate_uid = {**owned, 'savepath': '/手工副本', 'taskname': '独立任务'}
        self.config['tasklist'] = [shared, owned, duplicate_uid]
        self.confirm(shared)
        self.confirm(owned)
        peer = self.app.resources.save(self.payload([self.sources[0]]), work_key=self.resource['work_key'])
        self.assertNotEqual(peer['id'], self.resource['id'])
        self.confirm(shared, peer)
        try:
            self.app.delete_resource({'id': self.resource['id']})
        except ValueError:
            # An ambiguous configuration may require explicit operator review.
            self.app.resources.get(self.resource['id'])
        self.assertIn(shared, self.config['tasklist'])
        self.assertIn(duplicate_uid, self.config['tasklist'])
        self.assertEqual(self.app.resources.get(peer['id'])['work_key'], self.resource['work_key'])

    def test_editing_shared_task_does_not_grant_exclusive_ownership_to_deleted_registration(self):
        shared = self.task(self.sources[0])
        self.config['tasklist'] = [shared]
        self.confirm(shared)
        peer = self.app.resources.save(self.payload(self.sources[:1]), work_key=self.resource['work_key'])
        self.confirm(shared, peer)
        shared['taskname'] = '管理员调整了名称'
        self.app.delete_resource({'id': self.resource['id']})
        self.assertEqual(self.config['tasklist'], [shared])

    def test_saving_removed_backup_retires_only_this_registrations_task(self):
        main, backup = map(self.task, self.sources)
        independent = {**backup, 'savepath': '/独立', 'task_uid': 'manual'}
        self.config['tasklist'] = [main, backup, independent]
        self.confirm(main)
        self.confirm(backup)
        payload = {**self.payload(self.sources[:1]), 'id': self.resource['id']}
        with self.engine_lock, self.assertRaises(ValueError):
            self.app.save_resource(payload)
        self.assertEqual(len(self.app.resources.get(self.resource['id'])['source_links']), 2)
        saved = self.app.save_resource(payload)
        self.assertTrue(saved['followups'][0]['registered'])
        self.assertEqual(self.config['tasklist'], [main, independent])
        with closing(self.app.resources.connect()) as db:
            self.assertEqual([r[0] for r in db.execute('SELECT share_url FROM transfer_task_links')], self.sources[:1])
        with self.assertRaises(RegistrationRunUnverified):
            registration_run_scope(backup, self.config, db_path=self.app.web_path, service=self.service,
                                   read_live=lambda: self.config)
        self.app.save_resource(payload)
        self.assertEqual(self.config['tasklist'], [main, independent])

    def test_replacing_primary_or_backup_updates_runnable_tasks(self):
        main, backup = map(self.task, self.sources)
        independent = {**backup, 'savepath': '/独立', 'task_uid': 'manual'}
        self.config['tasklist'] = [main, backup, independent]
        self.confirm(main)
        self.confirm(backup)
        urls = list(self.sources)
        for index, new_url in [(1, self.sources[1] + '?pwd=new1'),
                               (0, 'https://pan.baidu.com/s/new-primary?pwd=new2')]:
            urls[index] = new_url
            form = {**self.payload(urls), 'id': self.resource['id']}
            for _ in range(2):
                saved = self.app.save_resource(form)
                self.assertEqual([row['url'] for row in saved['source_links']], urls)
                self.assertIn(independent, self.config['tasklist'])
                self.assertCountEqual([row['shareurl'] for row in self.config['tasklist']
                                       if row['savepath'] == '/节目'], urls)
                with closing(self.app.resources.connect()) as db:
                    links = db.execute('SELECT share_url FROM transfer_task_links WHERE resource_id=?',
                                       (saved['id'],))
                    self.assertCountEqual([row[0] for row in links], urls)

    def test_changing_primary_rebinds_the_existing_automatic_tracker(self):
        main, backup = map(self.task, self.sources)
        self.config['tasklist'] = [main, backup]
        self.confirm(main)
        self.confirm(backup)
        form = {**self.payload(self.sources), 'id':self.resource['id']}
        before = self.app.save_resource(form)
        self.assertTrue(before['followups'][0]['registered'])
        saved = self.app.save_resource({**self.payload(self.sources[1:]), 'id':self.resource['id']})
        self.assertTrue(saved['followups'][0]['registered'])
        with closing(self.app.resources.connect()) as db:
            rows = list(db.execute("SELECT id,status,json_extract(payload,'$.task.shareurl') FROM followups"))
            events = list(db.execute("SELECT * FROM followup_events"))
        self.assertEqual([tuple(r) for r in rows],[(before['followups'][0]['id'],'active',self.sources[1])])
        self.assertGreaterEqual(len(events),2)

    def test_moved_generated_task_cannot_become_independent_on_source_removal_or_deletion(self):
        main, backup = map(self.task, self.sources)
        self.config['tasklist'] = [main, backup]
        self.confirm(main)
        self.confirm(backup)
        form = {**self.payload(self.sources[:1]), 'id': self.resource['id']}
        for changed in ({'savepath': '/其他目录'}, {'account_name': '另一个账号'},
                        {'shareurl': 'https://pan.baidu.com/s/changed'}):
            moved = {**backup, **changed}
            self.config['tasklist'] = [main, moved]
            for action in (lambda: self.app.save_resource(form),
                           lambda: self.app.delete_resource({'id': self.resource['id']})):
                with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, '归属'):
                    action()
                self.assertEqual(self.config['tasklist'], [main, moved])
                self.assertEqual(len(self.app.resources.get(self.resource['id'])['source_links']), 2)
                with self.assertRaises(RegistrationRunUnverified):
                    registration_run_scope(moved, self.config, db_path=self.app.web_path,
                                           service=self.service, read_live=lambda: self.config)

    def test_changed_cached_task_is_fenced_until_the_source_is_explicitly_registered_again(self):
        main, backup = map(self.task, self.sources)
        self.config['tasklist'] = [main, backup]
        self.confirm(main)
        self.confirm(backup)
        self.app.save_resource({**self.payload(self.sources[:1]), 'id': self.resource['id']})
        cached = {**backup, 'savepath': '/其他目录', 'shareurl': 'https://pan.quark.cn/s/unrelated'}
        with self.assertRaisesRegex(RegistrationRunUnverified, '已移除'):
            registration_run_scope(cached, self.config, db_path=self.app.web_path,
                                   service=self.service, read_live=lambda: self.config)
        restored = {**backup, 'runweek': []}
        self.app.resources.save({**self.payload(self.sources), 'id': self.resource['id']})
        self.config['tasklist'].append(restored)
        self.confirm(restored)
        # Manual retry removes runweek for this process only.
        scope = registration_run_scope(backup, self.config, db_path=self.app.web_path,
                                       service=self.service, read_live=lambda: self.config)
        self.assertEqual(scope['resource']['id'], self.resource['id'])

    def test_edit_keeps_a_shared_backup_and_detaches_only_its_previous_owner(self):
        main, backup = map(self.task, self.sources)
        self.config['tasklist'] = [main, backup]
        self.confirm(main)
        self.confirm(backup)
        peer = self.app.resources.save(self.payload(self.sources[1:]), work_key=self.resource['work_key'])
        self.confirm(backup, peer)
        self.app.save_resource({**self.payload(self.sources[:1]), 'id': self.resource['id']})
        self.assertEqual(self.config['tasklist'], [main, backup])
        with closing(self.app.resources.connect()) as db:
            owners = list(db.execute('SELECT resource_id FROM transfer_task_links WHERE share_url=?', (self.sources[1],)))
        self.assertEqual([r[0] for r in owners], [peer['id']])

    def test_busy_engine_and_failed_persistence_do_not_acknowledge_retirement(self):
        self.config['tasklist'] = [self.task(self.sources[0])]
        self.confirm(self.config['tasklist'][0])
        with self.engine_lock:
            with self.assertRaises(ValueError):
                self.app.delete_resource({'id': self.resource['id']})
        self.assertEqual(self.app.resources.get(self.resource['id'])['id'], self.resource['id'])
        self.bridge['_save_config_to_db'] = lambda value: True  # mirror acknowledged, canonical database unchanged
        with self.assertRaises((ValueError, CasError)):
            self.app.delete_resource({'id': self.resource['id']})
        self.assertEqual(len(self.config['tasklist']), 1)
        self.assertEqual(self.app.resources.get(self.resource['id'])['id'], self.resource['id'])
        self.bridge['_save_config_to_db'] = self.persist
        self.app.delete_resource({'id': self.resource['id']})
        self.assertEqual(self.config['tasklist'], [])

    def test_removing_source_recovers_a_generated_task_not_yet_confirmed(self):
        main, backup = map(self.task, self.sources)
        other = {**backup, 'task_uid': 'independent', 'savepath': '/独立'}
        self.config['tasklist'] = [main,backup,other]
        self.confirm(main)
        self.app.save_resource({**self.payload(self.sources[:1]), 'id':self.resource['id']})
        self.assertEqual(self.config['tasklist'], [main,other])

    def test_unlinked_generated_task_cannot_run_after_registration_deletion(self):
        # Simulate a crash after appending the engine task but before its binding was saved.
        generated = self.task(self.sources[0])
        self.config['tasklist'] = [generated]
        self.app.delete_resource({'id': self.resource['id']})
        if generated in self.config['tasklist']:
            with self.assertRaises(RegistrationRunUnverified):
                registration_run_scope(generated, self.config, db_path=self.app.web_path, service=self.service,
                                       read_live=lambda: self.config)
