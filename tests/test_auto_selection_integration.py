import tempfile
import unittest
from unittest.mock import patch

from film_share.models import Drive, Folder
from film_share.web_services import WebApp


class AutoSelectionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = WebApp(self.temp.name)

    def tearDown(self):
        if hasattr(self.app, 'auto_selection'):
            self.app.auto_selection.stop()
        self.app.deliveries.close()
        self.temp.cleanup()

    def test_selector_is_part_of_web_application(self):
        self.assertTrue(hasattr(self.app, 'auto_selection'))

    def test_library_without_confirmed_complete_accounts_is_blocked(self):
        with patch.object(self.app, 'service_id', return_value='fixture'), \
             patch.object(self.app.remote, 'state', return_value={'accounts':[]}):
            result = self.app._selection_library()
        self.assertFalse(result['ready'])
        self.assertTrue(result['reason'])
        account = dict(drive='quark',account='fixture',enabled=True,linked=True,
                       accessible=True,status='partial')
        with patch.object(self.app, 'service_id', return_value='fixture'), \
             patch.object(self.app.remote, 'state', return_value={'accounts':[account]}):
            self.assertFalse(self.app._selection_library()['ready'])

    def test_complete_library_reads_every_folder_and_current_formal_title(self):
        folder = Folder(Drive.QUARK, 'fixture', 'id', '混淆目录名', '/一级/混淆目录名')
        self.app.catalog_titles.save('fixture',folder,'正式片名',0)
        account = dict(drive='quark',account='fixture',enabled=True,linked=True,
                       accessible=True,status='complete')
        with patch.object(self.app, 'service_id', return_value='fixture'), \
             patch.object(self.app.remote, 'state', return_value={'accounts':[account]}), \
             patch.object(self.app.remote, 'folders', return_value=[folder]):
            first = self.app._selection_library()
            self.app.catalog_titles.save('fixture',folder,'新的正式片名',1)
            second = self.app._selection_library()
        self.assertTrue(first['ready'])
        self.assertIn('混淆目录名',first['titles'])
        self.assertIn('正式片名',first['titles'])
        self.assertNotEqual(first['revision'],second['revision'])
        self.assertEqual(self.app.resource_list()['total'],0)

    def test_historical_import_is_not_evidence_of_current_cloud_content(self):
        self.app.import_inventory([dict(drive='quark',account='old-account',folder_id='old-id',
                                       name='旧作品',path='/旧作品')])
        account = dict(drive='quark',account='current',enabled=True,linked=True,
                       accessible=True,status='complete')
        with patch.object(self.app,'service_id',return_value='fixture'), \
             patch.object(self.app.remote,'state',return_value={'accounts':[account]}), \
             patch.object(self.app.remote,'folders',return_value=[]):
            result = self.app._selection_library()
        self.assertTrue(result['ready'])
        self.assertNotIn('旧作品',result['titles'])

    def test_search_reuses_enabled_sources_without_registering_or_transferring(self):
        rows = [dict(id='enabled',name='fixture',kind='html',enabled=True,url='https://example.test'),
                dict(id='disabled',name='off',kind='pansou',enabled=False,url='')]
        self.app.save_sources({'sources':rows})
        with patch.object(self.app,'discover_resource',return_value={'items':[]}) as search:
            self.app._selection_search('虚构作品')
        search.assert_called_once_with('search',{'source_ids':['enabled'],'keyword':'虚构作品'})
        self.assertEqual(self.app.resource_list()['total'],0)

    def test_complete_library_with_all_sources_disabled_is_blocked(self):
        self.app.save_sources({'sources':[
            dict(id='off',name='停用',kind='net',enabled=False,url='')]})
        account = dict(drive='quark',account='fixture',enabled=True,linked=True,
                       accessible=True,status='complete')
        with patch.object(self.app,'service_id',return_value='fixture'), \
             patch.object(self.app.remote,'state',return_value={'accounts':[account]}):
            result = self.app._selection_library()
        self.assertFalse(result['ready'])
        self.assertIn('资源来源',result['reason'])

    def test_prefill_rejects_candidate_not_bound_to_selection(self):
        selected = dict(id=1,title='虚构作品',status='pending',candidates=[
            dict(id=2,source_id='current',source_url='https://example.test/post',drives=['quark'])])
        with patch.object(self.app.auto_selection,'get_item',return_value=selected), \
             patch.object(self.app.discovery,'prefill') as read:
            with self.assertRaises(ValueError):
                self.app.auto_selection_prefill({'id':1,'candidate_id':3})
            read.assert_not_called()

    def test_prefill_keeps_selected_source_and_formal_title(self):
        selected = dict(id=1,title='虚构作品',status='pending',poster_url='',candidates=[
            dict(id=2,source_id='current',source_url='https://example.test/post',drives=['quark'])])
        with patch.object(self.app.auto_selection,'get_item',return_value=selected), \
             patch.object(self.app.discovery,'prefill',return_value={'title':'虚构作品','submitted':False}) as read:
            result = self.app.auto_selection_prefill({'id':1,'candidate_id':2})
        self.assertEqual(result['title'],'虚构作品')
        self.assertEqual(read.call_args.kwargs,dict(source_id='current',source_url='https://example.test/post'))
        self.assertFalse(result['submitted'])

    def test_prefill_does_not_switch_to_another_sources_latest_evidence(self):
        self.app.save_sources({'sources':[
            dict(id='one',name='one',kind='net',url='http://localhost:8001',enabled=True),
            dict(id='two',name='two',kind='net',url='http://localhost:8002',enabled=True)]})
        sources = self.app._discovery_sources()
        page = 'https://example.test/post/1'
        for source,link in zip(sources,('https://pan.quark.cn/s/first','https://pan.baidu.com/s/second')):
            self.app.discovery._upsert([self.app.discovery._safe_item(source,
                dict(title='虚构作品',url=page,description='更新至8集',cloud_links=[link]))])
        identifier = self.app.discovery_candidates()['items'][0]['id']
        selected = dict(id=1,title='虚构作品',status='pending',candidates=[
            dict(id=identifier,source_id='one',source_url=page,drives=['quark'])])
        with patch.object(self.app.auto_selection,'get_item',return_value=selected):
            detail = self.app.auto_selection_prefill({'id':1,'candidate_id':identifier})
        self.assertEqual(detail['quark_url'],'https://pan.quark.cn/s/first')
        self.assertEqual(detail['baidu_url'],'')
        self.assertEqual(self.app.resource_list()['total'],0)

    def test_prefill_rejects_source_kind_change_even_when_public_domain_matches(self):
        self.app.save_sources({'sources':[
            dict(id='one',name='one',kind='net',url='https://example.test',enabled=True)]})
        source = self.app._discovery_sources()[0]
        self.app.discovery._upsert([self.app.discovery._safe_item(source,
            dict(title='虚构作品',url='https://example.test/post/1',
                 cloud_links=['https://pan.quark.cn/s/fixture']))])
        identifier = self.app.discovery_candidates()['items'][0]['id']
        self.app.save_sources({'sources':[
            dict(id='one',name='one',kind='html',url='https://example.test',enabled=True)]})
        with self.assertRaises(ValueError):
            self.app.discovery.prefill(identifier,self.app._discovery_sources())

    def test_reused_source_page_cannot_mix_previous_works_links_into_dual_candidate(self):
        self.app.save_sources({'sources':[
            dict(id='one',name='one',kind='net',url='https://example.test',enabled=True)]})
        source = self.app._discovery_sources()[0]
        for title,link in (('旧作品','https://pan.baidu.com/s/oldfilm'),
                           ('新作品','https://pan.quark.cn/s/newfilm')):
            self.app.discovery._upsert([self.app.discovery._safe_item(source,
                dict(title=title,url='https://example.test/post/1',cloud_links=[link]))])
        candidates = self.app.discovery_candidates()
        status,_,choices = self.app.auto_selection._choices('新作品',candidates)
        self.assertEqual(status,'pending')
        self.assertEqual(choices[0]['drives'],['quark'])
        detail = self.app.discovery.prefill(choices[0]['id'],[source])
        self.assertEqual(detail['baidu_url'],'')
        self.assertEqual(detail['quark_url'],'https://pan.quark.cn/s/newfilm')


if __name__ == '__main__':
    unittest.main()
