import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from film_share.registration_destinations import (
    approve_folder_monitor, confirmed_destinations, resolve_registration_destinations,
)
from film_share.remote_library import RemoteLibrary, account_fingerprint
from film_share.resources import Resources
from film_share.transfer_links import TransferLinks


class RegistrationDestinationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'web.sqlite3'
        credentials = lambda: ('https://example.test', 'test')
        self.accounts = [{'name': '百度', 'drive_type': 'baidu'}, {'name': '夸克', 'drive_type': 'quark'}]
        self.data = {'accounts': self.accounts, 'tasklist': []}
        self.links = TransferLinks(path, credentials, lambda: self.data)
        self.resources = Resources(path)
        RemoteLibrary(path, credentials)
        self.app = SimpleNamespace(transfer_links=self.links, resources=self.resources, service_id=self.links.service)
        self.service = self.links.service()
        self.payload = {'title': '节目', 'description': '连载中', 'baidu_url': 'https://pan.baidu.com/s/baidu',
                        'quark_url': 'https://pan.quark.cn/s/quark'}
        self.resource = self.resources.save(self.payload)

    def resolve(self, resource=None):
        return resolve_registration_destinations(self.app, self.service, resource or self.resource, self.data)

    def task(self, drive, path, resource=None):
        resource = resource or self.resource
        account = next(a for a in self.accounts if a['drive_type'] == drive)
        task = {'taskname': resource['title'], 'account_name': account['name'],
                'shareurl': resource[drive + '_url'], 'savepath': path}
        self.data['tasklist'].append(task)
        self.links.confirm(resource['id'], resource['work_key'], task, self.links.task_key(task))
        return task

    def folder(self, path='/节目', fid='42', key=None):
        version = account_fingerprint(self.accounts[1])
        with closing(self.resources.connect()) as db, db:
            db.execute("""INSERT OR IGNORE INTO remote_accounts
                (service,drive,account,enabled,present,linked,account_fingerprint)
                VALUES (?,'quark','夸克',1,1,1,?)""", (self.service, version))
            db.execute("""INSERT OR IGNORE INTO remote_folders
                (service,drive,account,fid,path,account_fingerprint) VALUES (?,'quark','夸克',?,?,?)""",
                       (self.service, fid, path, version))
            db.execute("INSERT INTO remote_links VALUES (?,?,'quark','夸克',?)",
                       (self.service, key or self.resource['work_key'], fid))

    def test_each_drive_uses_its_registered_task(self):
        self.task('baidu', '/百度/节目')
        self.task('quark', '/夸克/节目')
        result = self.resolve()
        self.assertEqual(result['baidu'], {'drive': 'baidu', 'account': '百度', 'path': '/百度/节目',
                                          'folder_id': '', 'account_fingerprint': account_fingerprint(self.accounts[0])})
        self.assertEqual(result['quark']['path'], '/夸克/节目')

    def test_current_task_and_account_required_per_drive(self):
        self.task('baidu', '/节目')
        task = self.task('quark', '/节目')
        self.folder()
        self.accounts.append({'name': '夸克', 'drive_type': 'baidu'})
        self.assertEqual(set(self.resolve()), {'baidu'})
        self.accounts.pop()
        self.accounts[1]['cookie'] = 'new-login'
        self.assertEqual(set(self.resolve()), {'baidu'})
        self.accounts[1].pop('cookie')
        task['savepath'] = '/新目录'
        self.assertEqual(set(self.resolve()), {'baidu'})
        self.data['tasklist'].remove(task)
        self.assertEqual(set(self.resolve()), {'baidu'})

    def test_paths_must_be_explicitly_approved_for_this_work(self):
        self.task('quark', '/节目')
        self.assertFalse(self.resolve({**self.resource, 'work_key': 'different'}))
        other = self.resources.save({**self.payload, 'title': '另一作品'})
        self.assertFalse(self.resolve(other))
        edited = self.resources.save({**self.payload, 'id': self.resource['id'], 'quark_save_path': '/其他目录'})
        self.assertFalse(self.resolve(edited))
        self.resources.delete(edited['id'])
        self.assertFalse(self.resolve(edited))

    def test_confirmed_folder_alone_is_bound_to_current_account(self):
        self.folder()
        self.assertEqual(self.resolve()['quark']['folder_id'], '42')
        self.accounts[1]['cookie'] = 'new-login'
        self.assertFalse(self.resolve())

    def test_missing_task_can_only_resume_reads_after_exact_explicit_approval(self):
        self.resource = self.resources.save({**self.payload, 'id': self.resource['id'], 'quark_save_path': '/节目'})
        task = self.task('quark', '/节目')
        self.folder()
        with closing(self.resources.connect()) as db, db:
            db.execute("UPDATE remote_accounts SET status='complete',generation=1")
            db.execute("UPDATE remote_folders SET generation=1")
            db.commit()
            old = self.resolve()['quark']
            db.execute("""INSERT INTO registration_owned_sync
                (service,resource_id,drive,scope,target,resource_version,checked_at,next_check,observed_at)
                VALUES (?,?,'quark','',?,?,1,100,'observed')""",
                (self.service, self.resource['id'], json.dumps(old), self.resource['updated_at']))
            db.commit()
            def approve(apply):
                approve_folder_monitor(db, self.service, self.resource['id'], 'quark', self.data, apply=apply)
            with self.assertRaises(ValueError):
                approve(True)
            self.data['tasklist'].clear()
            self.assertFalse(self.resolve())
            approve(False)
            self.assertFalse(self.resolve())
            approve(True)
            self.assertEqual(self.resolve()['quark'], old)
            self.assertEqual(db.execute('SELECT next_check FROM registration_owned_sync').fetchone()[0], 0)
            self.assertFalse(confirmed_destinations(db, self.service, self.resource, self.data))
            self.assertEqual(self.data['tasklist'], [])
            self.assertEqual(self.links.current_for_resources(self.service, [self.resource],
                             lambda: self.data)[self.resource['id']]['stale_count'], 1)
            self.data['tasklist'].append({**task, 'savepath': '/新目录'})
            self.assertFalse(self.resolve())
            self.data['tasklist'][:] = [{**task, 'shareurl': 'https://pan.quark.cn/s/other'}]
            self.assertFalse(self.resolve())
            self.data['tasklist'].clear()
            self.accounts[1]['cookie'] = 'another-user'
            self.assertFalse(self.resolve())
            self.accounts[1].pop('cookie')
            db.execute('UPDATE remote_accounts SET generation=2')
            db.commit()
            self.assertFalse(self.resolve())
            db.execute('UPDATE remote_folders SET generation=2')
            db.commit()
            self.assertEqual(self.resolve()['quark'], old)
            db.execute("UPDATE discovered_resources SET updated_at='new-version'")
            db.commit()
            self.assertFalse(self.resolve(self.resources.get(self.resource['id'])))

    def test_ambiguous_or_shared_folders_are_skipped(self):
        self.folder()
        self.folder('/别名', '43')
        self.assertFalse(self.resolve())
        edited = self.resources.save({**self.payload, 'id': self.resource['id'], 'quark_save_path': '/节目'})
        self.assertEqual(self.resolve(edited)['quark']['path'], '/节目')
        self.folder('/节目/另一作品', '44', key='different')
        self.assertFalse(self.resolve(edited))

    def test_work_destinations_may_not_overlap_on_same_account(self):
        self.task('quark', '/节目')
        other = self.resources.save({**self.payload, 'title': '另一作品'})
        self.task('quark', '/节目/第二部', other)
        self.assertFalse(self.resolve())
        self.assertFalse(self.resolve(other))

    def test_root_and_relative_directories_are_not_scanned(self):
        self.folder('/', 'root')
        self.assertFalse(self.resolve())
        self.task('quark', '节目')
        self.assertFalse(self.resolve())

    def test_legacy_pause_marker_does_not_change_destination(self):
        task = self.task('quark', '/节目')
        task['shareurl_ban'] = '分享为空，文件已被分享者删除'
        self.assertEqual(self.resolve()['quark']['path'], '/节目')
        self.links.confirm(self.resource['id'], self.resource['work_key'], task, self.links.task_key(task))
        del task['shareurl_ban']
        self.assertEqual(self.resolve()['quark']['path'], '/节目')

    def test_unconfirmed_writer_contaminates_saved_folder(self):
        task = self.task('quark', '/节目')
        self.task('baidu', '/节目')
        external = {**task, 'shareurl': 'https://pan.quark.cn/s/other'}
        self.data['tasklist'].append(external)
        self.assertEqual(set(self.resolve()), {'baidu'})
        external['account_name'] = 'auto'
        self.assertEqual(set(self.resolve()), {'baidu'})

    def test_missing_work_key_keeps_foreign_directory_conflict_visible(self):
        self.task('quark', '/节目')
        other = self.resources.save({**self.payload, 'title': '另一作品'})
        old = self.task('quark', '/节目/第二部', other)
        self.data['tasklist'].remove(old)
        with closing(self.resources.connect()) as db, db:
            db.execute("UPDATE discovered_resources SET payload=json_remove(payload,'$.work_key') WHERE id=?",
                       (other['id'],))
        self.assertFalse(self.resolve())
        self.assertFalse(self.resolve(self.resources.get(other['id'])))

    def test_same_work_can_use_two_confirmed_sources_in_one_folder(self):
        self.task('quark', '/节目')
        peer = self.resources.save({**self.payload, 'quark_url': 'https://pan.quark.cn/s/another'})
        self.task('quark', '/节目', peer)
        self.assertEqual(self.resolve()['quark']['path'], '/节目')
        self.assertEqual(self.resolve(peer)['quark']['path'], '/节目')

    def test_multiple_quality_tasks_for_exact_registered_source_share_folder(self):
        source = self.task('baidu', '/节目')
        self.data['tasklist'].append({**source, 'pattern': '2160p'})
        self.assertEqual(self.resolve()['baidu']['path'], '/节目')
