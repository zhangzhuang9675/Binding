import copy
import tempfile
import unittest
from pathlib import Path

from film_share.followup import Followups, task_key
from film_share.models import Drive, Folder
from film_share.resources import Resources
from film_share.store import Store
from tests.test_followup import FakeClient, files
from tests.test_resource_submission import EngineFixture


class UpdatePrerequisites(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.resources = Resources(self.path / 'web.sqlite3')

    def resource(self, **changes):
        return self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1,
            'description': '连载中 共24集 更新至8集',
            'quark_url': 'https://pan.quark.cn/s/old', 'quark_folder': '原名', **changes})

    def submit(self, resource, engine, **kwargs):
        with Store(str(self.path / 'state.sqlite3')) as store:
            return self.resources.submit(resource['id'], {'quark_account': 'q', 'quark_save_path': '/影视'},
                [{'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True}],
                store, engine.client(), service='test-service', **kwargs)

    def test_existing_confirmed_partial_directory_registers_watch_at_original_path(self):
        engine = EngineFixture()
        folder = Folder(Drive.QUARK, 'q', 'existing', '改写名', '/老仓库/改写名')
        result = self.submit(self.resource(), engine, folders=[folder], confirmed=[folder])
        self.assertEqual(result['results'][0]['status'], 'submitted')
        self.assertTrue(result['results'][0]['scheduled'])
        self.assertEqual(engine.tasks[0]['savepath'], folder.path)
        self.assertEqual(engine.writes[-1][1]['tasklist'][0]['savepath'], folder.path)

    def test_ambiguous_confirmed_directories_cannot_start_watch(self):
        engine = EngineFixture()
        folders = [Folder(Drive.QUARK, 'q', str(n), str(n), f'/影视/{n}') for n in (1, 2)]
        result = self.submit(self.resource(), engine, folders=folders, confirmed=folders)
        self.assertEqual(result['results'][0]['status'], 'review')
        self.assertEqual(engine.writes, [])

    def test_explicit_submit_can_retry_a_known_rejection_after_engine_recovers(self):
        engine = EngineFixture()
        resource = self.resource(description='24集全')
        actual_transport = engine.transport
        def reject(method, path, body):
            if path == '/run_script_now':
                return 403, b'{}'
            return actual_transport(method, path, body)
        engine.transport = reject
        self.assertEqual(self.submit(resource, engine)['results'][0]['status'], 'failed')
        engine.transport = actual_transport
        self.assertEqual(self.submit(resource, engine)['results'][0]['status'], 'submitted')
        self.assertEqual(len(engine.writes), 1)

    def followup(self, resource):
        client = FakeClient()
        core = Followups(self.path / 'web.sqlite3', lambda: ('http://fixture', 'fixture'),
                         self.resources, client_factory=lambda *_: client)
        registered = core.register({'resource_id': resource['id'], 'task_index': 0,
                                    'task_key': task_key(client.task), 'total_episodes': 24})
        return core, client, registered['id']

    def test_baseline_event_records_episode_evidence_without_update(self):
        core, client, identifier = self.followup(self.resource())
        client.sources[client.task['shareurl']]['state'] = 'available'
        core.check(identifier)
        baseline = next(event for event in core.state()['events'] if event['kind'] == 'baseline')
        self.assertEqual(baseline['detail']['baseline_episodes'], [1, 2])
        self.assertFalse(any(event['kind'] == 'update' for event in core.state()['events']))

    def test_complete_target_check_has_explicit_evidence_even_without_new_episode(self):
        core, client, identifier = self.followup(self.resource())
        client.sources[client.task['shareurl']]['state'] = 'available'
        self.assertTrue(core.check(identifier).get('target_checked'))
        self.assertTrue(core.check(identifier).get('target_checked'))
        client.snapshot['complete'] = False
        self.assertFalse(core.check(identifier).get('target_checked', False))

    def test_other_drive_quality_cannot_authorize_wrong_version_replacement(self):
        resource = self.resource(description='连载中 共24集 更新至2集',
            quark_folder='Show1080p', baidu_folder='Show4K')
        core, client, identifier = self.followup(resource)
        candidate = self.resource(description='连载中 共24集 更新至3集',
            quark_folder='Show4K', baidu_folder='Show1080p', quark_url='https://pan.quark.cn/s/new')
        client.sources[candidate['quark_url']] = {'state': 'available', 'complete': True, 'files': files(1, 2, 3)}
        core.check(identifier)
        self.assertEqual(client.writes, [])
        self.assertEqual(core.state()['active'][0]['status'], 'waiting_source')

    def test_ambiguous_resolution_metadata_does_not_authorize_replacement(self):
        core, client, identifier = self.followup(self.resource(description='1080p / 4K 连载中 共24集'))
        candidate = self.resource(description='1080p / 4K 连载中 共24集',
                                  quark_url='https://pan.quark.cn/s/ambiguous')
        client.sources[candidate['quark_url']] = {'state': 'available', 'complete': True, 'files': files(1, 2, 3)}
        core.check(identifier)
        self.assertEqual(client.writes, [])


if __name__ == '__main__':
    unittest.main()
