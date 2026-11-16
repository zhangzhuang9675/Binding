import json
import tempfile
import unittest
from unittest.mock import patch

from film_share.web_services import WebApp
from film_share.web_store import WebStore


class AcquisitionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = WebApp(self.temp.name)

    def tearDown(self):
        self.app.deliveries.close()
        self.temp.cleanup()

    def source(self, **changes):
        return dict(id='cs', name='搜索服务', kind='cloudsaver', enabled=True,
                    url='http://127.0.0.1:8008', username='local-user', **changes)

    def test_service_credentials_are_private_and_preserved_only_for_same_identity(self):
        row = self.source(password='fixture-password', api_token='fixture-token')
        result = self.app.save_sources({'sources': [row]})
        self.assertNotIn('fixture-password', json.dumps(result))
        self.assertNotIn('fixture-token', json.dumps(result))
        public = result['sources'][0]
        self.assertTrue(public['password_configured'])
        self.assertTrue(public['api_token_configured'])
        self.assertNotIn('fixture-password', json.dumps(self.app.state()))
        saved = self.app.save_sources({'sources': [{**public, 'password': '', 'api_token': ''}]})
        self.assertTrue(saved['sources'][0]['password_configured'])
        runtime = self.app._discovery_sources()[0]
        self.assertEqual(runtime['_password'], 'fixture-password')
        revision = runtime['_secret_revision']
        self.app.save_sources({'sources': [{**public, 'password': 'replacement'}]})
        self.assertNotEqual(self.app._discovery_sources()[0]['_secret_revision'], revision)
        changed = self.app.save_sources({'sources': [{**public, 'url': 'http://127.0.0.1:8010'}]})
        self.assertFalse(changed['sources'][0]['password_configured'])
        self.assertFalse(changed['sources'][0]['api_token_configured'])

    def test_clear_delete_and_username_change_drop_credentials(self):
        public = self.app.save_sources({'sources': [self.source(password='fixture-password')]})['sources'][0]
        self.app.save_sources({'sources': [{**public, 'clear_password': True}]})
        self.assertFalse(self.app._discovery_sources()[0].get('_password'))
        public = self.app.save_sources({'sources': [self.source(password='fixture-password')]})['sources'][0]
        changed = self.app.save_sources({'sources': [{**public, 'username': 'different-user'}]})
        self.assertFalse(changed['sources'][0]['password_configured'])
        self.app.save_sources({'sources': [{'id':'tg', 'name':'频道', 'kind':'telegram', 'url':'https://t.me/s/fixture_channel', 'enabled':True}]})
        with WebStore(self.app.web_path) as store:
            self.assertNotIn('cs', store.settings().get('resource_source_secrets', {}))

    def test_draft_check_does_not_forward_old_password_to_changed_server(self):
        public = self.app.save_sources({'sources':[self.source(password='fixture-password')]})['sources'][0]
        with patch.object(self.app.discovery, 'check_source', return_value={'status':'available'}) as probe:
            self.app.check_resource_source({'source': {**public, 'url':'http://127.0.0.1:8010'}})
            self.assertFalse(probe.call_args.args[0].get('_password'))
            self.app.check_resource_source({'source': {**public, 'password':'draft-secret'}})
            self.assertEqual(probe.call_args.args[0]['_password'], 'draft-secret')
        self.assertEqual(self.app._discovery_sources()[0]['_password'], 'fixture-password')

    def test_disabled_optional_sources_allow_missing_address_and_telegram_is_validated(self):
        for kind in ('cloudsaver', 'pansou', 'net'):
            result = self.app.save_sources({'sources':[dict(id=kind, name=kind, kind=kind, enabled=False, url='')]})
            self.assertFalse(result['sources'][0]['enabled'])
        for url in ('https://evil.test/s/channel', 'https://t.me/+private', 'https://t.me/s/a/42'):
            with self.assertRaises(ValueError):
                self.app.save_sources({'sources':[dict(id='tg',name='频道',kind='telegram',enabled=True,url=url)]})

    def test_service_results_persist_and_prefill_without_visiting_share_or_registering(self):
        self.app.save_sources({'sources':[self.source(password='fixture-password')]})
        item = dict(title='虚构作品',url='https://pan.quark.cn/s/fixture',description='连载中 更新至8集 共24集',
                    cloud_links=['https://pan.quark.cn/s/fixture'],cloud_type='quark')
        with patch('film_share.service_discovery.search', return_value={'items':[item], 'has_more':False}) as search:
            result = self.app.discover_resource('search', {'source_ids':['cs'],'keyword':'虚构'})
        self.assertEqual(search.call_args.args[0]['_password'], 'fixture-password')
        identifier = result['items'][0]['id']
        with patch('film_share.resource_discovery._fetch', side_effect=AssertionError('must not access shares')):
            detail = self.app.prefill_discovery_candidate({'id':identifier})
        self.assertEqual(detail['quark_url'], item['url'])
        self.assertEqual(detail['analysis']['latest_episode'], 8)
        self.assertFalse(detail['submitted'])
        self.assertEqual(self.app.resource_list()['total'], 0)
        with patch.object(self.app, '_work_task_candidates', return_value=[]):
            saved = self.app.save_resource({key:detail[key] for key in
                ('title','year','season','source_page','description','poster_url','baidu_url','quark_url','baidu_folder','quark_folder')})
        self.assertEqual(saved['quark_url'], item['url'])
        persisted = self.app.discovery_candidates()['items'][0]
        self.assertEqual(persisted['id'], identifier)
        self.assertNotIn('fixture-password', json.dumps(persisted))
        self.app.save_sources({'sources':[{**self.source(), 'url':'http://127.0.0.1:8010'}]})
        with self.assertRaises(ValueError):
            self.app.prefill_discovery_candidate({'id':identifier})
        self.app.save_sources({'sources':[{**self.source(), 'enabled':False}]})
        with self.assertRaises(ValueError):
            self.app.prefill_discovery_candidate({'id':identifier})

    def test_candidate_prefill_rejects_invalid_and_missing_identifiers(self):
        for payload in ({'id':True},{'id':-1},{'id':999},{'id':1,'url':'https://evil.test'}):
            with self.assertRaises(ValueError):
                self.app.prefill_discovery_candidate(payload)

    def test_mixed_next_page_keeps_completed_service_without_requery(self):
        self.app.save_sources({'sources':[self.source(password='fixture-password'),
            dict(id='html',name='网页',kind='html',enabled=True,url='https://fixture.example')]})
        with patch('film_share.service_discovery.search', return_value={'items':[], 'has_more':False}) as service, \
             patch('film_share.resource_discovery.search', return_value={'items':[], 'has_more':True,'next_page':2}):
            self.app.discover_resource('search', {'source_ids':['cs','html'],'keyword':'虚构'})
            result = self.app.discover_resource('search', {'source_ids':['cs','html'],'keyword':'虚构','page':2})
        self.assertEqual(service.call_count, 1)
        self.assertEqual(result['sources'][0]['status'], 'available')
        self.assertEqual(result['sources'][0]['count'], 0)

    def test_summary_without_description_preserves_same_source_detail(self):
        self.app.save_sources({'sources':[self.source(password='fixture-password')]})
        item = dict(title='虚构作品',url='https://pan.quark.cn/s/fixture',description='连载中 更新至8集 共24集',
                    cloud_links=['https://pan.quark.cn/s/fixture'],cloud_type='quark')
        source = self.app._discovery_sources()[0]
        self.app.discovery._upsert([self.app.discovery._safe_item(source,item)])
        self.app.discovery._upsert([self.app.discovery._safe_item(source,{**item,'description':''})])
        identifier = self.app.discovery_candidates()['items'][0]['id']
        self.assertEqual(self.app.prefill_discovery_candidate({'id':identifier})['analysis']['latest_episode'], 8)

    def test_service_username_changes_invalidate_its_credentials(self):
        for kind in ('pansou', 'net'):
            row = dict(id=kind,name=kind,kind=kind,url='http://localhost:8099',enabled=True,
                       username='alice',api_token='fixture-token')
            public = self.app.save_sources({'sources':[row]})['sources'][0]
            self.assertEqual(public.get('username'), 'alice')
            changed = self.app.save_sources({'sources':[{**public,'username':'bob'}]})['sources'][0]
            self.assertFalse(changed['api_token_configured'])

    def test_prefill_uses_current_source_evidence_not_old_identity_links(self):
        self.app.save_sources({'sources':[self.source(password='fixture-password')]})
        original = self.app._discovery_sources()[0]
        url = 'https://fixture.example/post/1'
        self.app.discovery._upsert([self.app.discovery._safe_item(original,
            dict(title='旧服务标题',url=url,cloud_links=['https://pan.baidu.com/s/old']))])
        self.app.save_sources({'sources':[{**self.source(), 'url':'http://localhost:8010'}]})
        current = self.app._discovery_sources()[0]
        self.app.discovery._upsert([self.app.discovery._safe_item(current,
            dict(title='当前服务标题',url=url,cloud_links=['https://pan.quark.cn/s/current']))])
        identifier = self.app.discovery_candidates()['items'][0]['id']
        detail = self.app.prefill_discovery_candidate({'id':identifier})
        self.assertEqual(detail['title'], '当前服务标题')
        self.assertEqual(detail['baidu_url'], '')
        self.assertEqual(detail['quark_url'], 'https://pan.quark.cn/s/current')

    def test_empty_candidate_title_prefills_blank_for_manual_confirmation(self):
        self.app.save_sources({'sources':[self.source(password='fixture-password')]})
        source = self.app._discovery_sources()[0]
        self.app.discovery._upsert([self.app.discovery._safe_item(source,
            dict(title='',description='',url='https://pan.quark.cn/s/empty',
                 cloud_links=['https://pan.quark.cn/s/empty']))])
        identifier = self.app.discovery_candidates()['items'][0]['id']
        detail = self.app.prefill_discovery_candidate({'id':identifier})
        self.assertEqual(detail['title'], '')
        self.assertEqual(detail['quark_url'], 'https://pan.quark.cn/s/empty')
        self.assertFalse(detail['submitted'])


if __name__ == '__main__':
    unittest.main()
