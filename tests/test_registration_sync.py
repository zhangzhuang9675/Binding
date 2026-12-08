import tempfile
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

from film_share.cas_client import CasError
from film_share.registration_sync import RegistrationSync, _combine, _description
from film_share.remote_library import service_identity
from film_share.resources import Resources
from film_share.web_store import WebStore


class RegistrationSyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = temp.name + '/web.sqlite3'
        with WebStore(path) as store:
            store.update({'quark_account': 'Q', 'baidu_account': 'B'})
        self.resources = Resources(path)
        self.form = {'title': '示例剧', 'season': 1, 'description': '更新至3集，中文字幕',
                     'baidu_url': 'https://pan.baidu.com/s/demo', 'quark_url': 'https://pan.quark.cn/s/demo'}
        self.row = self.resources.save(self.form)
        self.credentials = ('http://fixture.invalid', 'fixture')
        self.service = service_identity(*self.credentials)
        app = SimpleNamespace(resources=self.resources, credentials=lambda: self.credentials)
        self.client = Mock()
        self.accounts = [{'name': 'Q', 'drive_type': 'quark'}, {'name': 'B', 'drive_type': 'baidu'}]
        self.client.read_data.return_value = {'accounts': self.accounts, 'tasklist': []}
        self.worker = RegistrationSync(app, lambda *_: self.client)

    def snapshot(self, latest, total=None):
        label = '示例剧' + (f' 共{total}集' if total else '')
        return {'state': 'available', 'complete': True, 'labels': [label], 'description': f'更新至第{latest}集',
                'files': [{'name': f'第{latest}集.mp4', 'path': f'第{latest}集.mp4', 'size': 100}]}

    def retry(self):
        with closing(self.resources.connect()) as db, db:
            db.execute('UPDATE registration_source_sync SET next_check=0')

    def project(self):
        return self.worker.project(self.service, self.resources.all()).get(self.row['id'], {})

    def test_persists_verified_progress_preserves_notes_and_skips_fresh_sources(self):
        self.client.registration_source.side_effect = lambda a, u: self.snapshot(8 if a == 'B' else 7, 24)
        self.worker.cycle()
        values = self.project()
        self.assertEqual((values['latest_episode'], values['total_episodes'], values['latest_unit']), (8, 24, '集'))
        self.assertEqual(values['description'], '更新至第8集，中文字幕，共24集')
        self.assertEqual(self.resources.get(self.row['id'])['description'], self.form['description'])
        self.worker.cycle()
        self.assertEqual(self.client.registration_source.call_count, 2)
        self.retry()
        self.client.registration_source.side_effect = CasError('unavailable')
        self.worker.cycle()
        self.assertEqual(self.project(), values)

    def test_disagreement_preserves_total_but_valid_latest_advances(self):
        self.client.registration_source.side_effect = lambda *args: self.snapshot(6, 20)
        self.worker.cycle()
        self.retry()
        self.client.registration_source.side_effect = lambda a, u: self.snapshot(10, 21 if a == 'B' else 22)
        self.worker.cycle()
        self.assertEqual((self.project()['total_episodes'], self.project()['latest_episode']), (20, 10))
        self.assertEqual(self.project()['description'], '更新至第10集，中文字幕，共20集')
        self.retry()
        self.client.registration_source.side_effect = lambda a, u: self.snapshot(7) if a == 'B' else {'state':'unavailable'}
        self.worker.cycle()
        self.assertEqual(self.project()['latest_episode'], 10)

    def test_edit_replacing_source_discards_old_projection_and_inflight_reply(self):
        self.client.registration_source.side_effect = lambda *args: self.snapshot(8)
        self.worker.cycle()
        self.assertEqual(self.project()['latest_episode'], 8)
        self.retry()
        def changed(*args):
            self.resources.save({**self.form, 'id': self.row['id'], 'baidu_url': 'https://pan.baidu.com/s/replaced'})
            return self.snapshot(15)
        self.client.registration_source.side_effect = changed
        self.worker.cycle()
        self.assertEqual(self.project(), {})

    def test_only_current_account_readback_can_publish_a_new_result(self):
        original = {'accounts': self.accounts, 'tasklist': []}
        replacement = {'accounts': [{**a, 'cookie':'replaced'} for a in self.accounts], 'tasklist': []}
        self.client.read_data.side_effect = [original, replacement, original, CasError('offline')]
        self.client.registration_source.side_effect = lambda *args: self.snapshot(8)
        self.worker.cycle()
        self.worker.cycle()
        self.assertFalse(self.project())

    def test_expired_backup_and_proven_primary_finale_vs_unavailable_backup(self):
        main, backup = self.form['baidu_url'], 'https://pan.baidu.com/s/backup'
        form = {**self.form, 'quark_url':'', 'id': self.row['id'], 'corrections':{'series_status':'ongoing'},
                'source_links':[{'drive':'baidu','url':url} for url in (main,backup)]}
        self.row = self.resources.save(form)
        last, state = 2, 'invalid'
        self.client.registration_source.side_effect = lambda a, u: (
            self.snapshot(last, 3) if u == main else {'state':state,'complete':False})
        self.worker.cycle()
        self.retry()
        last, state = 3, 'unavailable'
        self.worker.cycle()
        self.assertFalse(self.project().get('new_completion'))
        self.retry()
        state = 'invalid'
        self.worker.cycle()
        self.assertTrue(self.project().get('new_completion'))
        reordered = self.resources.save({**form, 'source_links':list(reversed(form['source_links']))})
        self.assertEqual(reordered['series_status_updated_at'],self.row['series_status_updated_at'])
        self.assertTrue(self.worker.project(self.service,[reordered])[reordered['id']]['new_completion'])

    def test_date_only_or_incomplete_shares_preserve_original_fields(self):
        self.client.registration_source.side_effect = lambda a, u: (
            {'state': 'available', 'complete': True, 'files': [{'name':'20261129.mp4','size':30}]}
            if a == 'B' else {**self.snapshot(6, 20), 'complete':False})
        self.worker.cycle()
        self.assertEqual(self.project(), {})

    def test_textual_source_notice_updates_even_without_episode_evidence(self):
        old = {'latest': [6, '期']}
        progress, observed = _combine(old, [{'note':'每周六更新', 'unit':None}], self.row, all_read=True)
        self.assertTrue(observed)
        self.assertEqual(progress['latest'], [6, '期'])
        self.assertEqual(_description('中文字幕', progress), '中文字幕 · 每周六更新')
        self.assertEqual(_combine(progress, [], self.row, all_read=False), (progress, False))

    def test_scoped_season_is_preserved_without_combining_old_and_new_season_counts(self):
        old = {'season': 3, 'latest': [12, '期'], 'total': [12, '期']}
        current = {'season': 4, 'latest_episode': 2, 'unit': '期'}
        self.assertEqual(_combine(old, [current], self.row, all_read=False), (old, False))
        result, observed = _combine(old, [current], self.row, all_read=True)
        self.assertTrue(observed)
        self.assertEqual(result, {'season': 4, 'latest': [2, '期']})
