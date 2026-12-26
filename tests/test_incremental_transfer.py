import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from film_share.web_store import WebStore
from integrations import cas_incremental_transfer as transfer
from tests.test_registration_source_bridge import baidu_row, reply, scan


class IncrementalTransferTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = Path(temp.name) / 'web.sqlite3'
        with WebStore(db):
            pass
        env = patch.dict(os.environ, BINDING_REGISTRATION_DB=str(db))
        env.start()
        self.addCleanup(env.stop)
        self.resource = {'title': '示例节目', 'season': 4, 'work_key': 'example'}
        self.scope = dict(service='local', drive='baidu', account='fixture', account_fingerprint='identity',
                          path='/示例节目', folder_id='', resource=self.resource, managed_pattern=True)
        self.task = dict(taskname='示例节目', shareurl='https://pan.baidu.com/s/test', account_name='fixture',
                         pattern=r'(?i)(?#start_episode=1)\bE[0-9]+', update_subdir='(?!)')
        self.rename = Mock()
        self.rename.magic_regex_conv.side_effect = lambda p, r: (p, r)
        self.src = {'state': 'available', 'complete': True, 'labels': ['示例节目'], 'files': [
            self.file('示例节目第8期上.mp4', '1'), self.file('示例节目第8期下.mp4', '2'),
            self.file('花絮第9期.mp4', '3'), self.file('另一节目第10期.mkv', '4')]}
        self.owned = self.snapshot('示例节目第8期（上）.mkv')
        self.adapter = Mock()
        self.adapter.save_file.return_value = {'code': 0, 'data': {'_sync': True, 'save_as_top_fids': ['22']}}
        self.source = self.patch('read_transfer_source', return_value=(self.src, 'share', 'session'))
        self.destination = self.patch('_owned', return_value=self.owned)
        self.members = self.patch('_members', return_value={})

    def patch(self, name, **kwargs):
        item = patch.object(transfer, name, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def snapshot(self, *names):
        return {'complete': True, 'folder_id': self.scope['path'], 'files': [
            {'name': n, 'size': 400, 'path': self.scope['path'] + '/' + n} for n in names]}

    @staticmethod
    def file(name, fid):
        return {'name': name, 'path': name, 'size': 400, 'save_fid': fid, 'save_token': 'token' + fid}

    def execute(self, recheck=None):
        return transfer.execute_registered(self.adapter, self.task, self.scope, self.rename,
                                           recheck or (lambda: self.scope))

    def test_only_missing_lower_segment_is_dispatched_and_pending_is_not_replayed(self):
        self.assertTrue(self.execute())
        self.adapter.save_file.assert_called_once_with(['2'], ['token2'], '/示例节目', 'share', 'session',
                                                      file_names=['示例节目第8期下.mp4'])
        self.assertFalse(self.execute())
        self.assertEqual(self.adapter.save_file.call_count, 1)
        self.adapter.mkdir.assert_not_called()
        self.adapter.delete.assert_not_called()

    def test_late_external_copy_with_a_different_filename_and_scope_change_cancel_writes(self):
        self.destination.side_effect = [self.owned, self.snapshot('示例节目第8期（上）.mkv', '示例节目第8期（下）.mkv')]
        self.assertFalse(self.execute())
        self.destination.side_effect = None
        with self.assertRaises(ValueError):
            self.execute(Mock(side_effect=[self.scope, {**self.scope, 'path': '/other'}]))
        self.adapter.save_file.assert_not_called()

    def test_unknown_ack_does_not_resubmit_or_create_directories_after_restart(self):
        self.adapter.save_file.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.execute()
        self.destination.return_value = {'complete': True, 'folder_id': None, 'files': []}
        self.src['files'] = [self.file('示例节目第8期下.mp4', '2')]
        self.assertFalse(self.execute())
        self.adapter.mkdir.assert_not_called()
        self.assertEqual(self.adapter.save_file.call_count, 1)

    def test_existing_catalog_alternative_blocks_creation_of_missing_generated_target(self):
        self.scope['alternate_folder'] = True
        self.destination.return_value = {'complete': True, 'folder_id': None, 'files': []}
        with self.assertRaisesRegex(ValueError, '仓库已有同片名目录'):
            self.execute()
        self.adapter.mkdir.assert_not_called()
        self.adapter.save_file.assert_not_called()
        self.source.assert_not_called()

    def test_quark_uses_selected_leaf_id_and_its_own_token(self):
        self.scope['drive'] = 'quark'
        self.adapter.save_file.return_value = {'code': 0, 'data': {'task_id': 'q'}}
        self.adapter.BASE_URL = 'https://example.invalid'
        self.adapter._send_request.return_value = reply({'code': 0, 'data': {
            'status': 2, 'save_as': {'save_as_top_fids': ['22']}}})
        self.assertTrue(self.execute())
        self.adapter.save_file.assert_called_once_with(['2'], ['token2'], '/示例节目', 'share', 'session')

    def test_local_preflight_rejection_releases_only_that_batch_for_the_next_run(self):
        self.adapter.save_file.side_effect = [
            {'code': 1, '_not_submitted': True}, {'code': 0, 'data': {'_sync': True, 'save_as_top_fids': ['2']}}]
        with self.assertRaises(ValueError):
            self.execute()
        self.assertTrue(self.execute())

    def test_transient_destination_preflight_is_retried_then_marked_recoverable(self):
        self.patch('PREFLIGHT_BACKOFF', new=(0, 0))
        self.destination.side_effect = [ValueError('目标目录未核实')] * 3
        with self.assertRaises(transfer.PreflightUnavailable) as raised:
            self.execute()
        self.assertEqual(raised.exception.phase, '目标目录')
        self.assertEqual(self.destination.call_count, 3)
        self.source.assert_not_called()
        self.adapter.save_file.assert_not_called()

    def test_transient_destination_preflight_recovers_before_any_remote_write(self):
        self.patch('PREFLIGHT_BACKOFF', new=(0, 0))
        self.destination.side_effect = [ValueError('目标目录未核实'), self.owned, self.owned]
        self.assertTrue(self.execute())
        self.assertEqual(self.destination.call_count, 3)
        self.source.assert_called_once()
        self.adapter.save_file.assert_called_once()

    def test_incomplete_source_preflight_is_retried_without_dispatching_partial_data(self):
        self.patch('PREFLIGHT_BACKOFF', new=(0, 0))
        self.source.side_effect = [ValueError('来源目录未读完整'), (self.src, 'share', 'session')]
        self.assertTrue(self.execute())
        self.assertEqual(self.source.call_count, 2)
        self.adapter.save_file.assert_called_once()

    def test_definitive_unsent_batch_is_split_without_replaying_successful_parts(self):
        self.destination.return_value = self.snapshot()
        self.src['files'] = [
            self.file('示例节目第8期下.mp4', '2'),
            self.file('示例节目第9期上.mp4', '3'),
            self.file('示例节目第10期上.mp4', '4'),
        ]
        self.adapter.save_file.side_effect = [
            {'code': 0, '_not_submitted': True},
            {'code': 0, 'data': {'_sync': True, 'save_as_top_fids': ['12']}},
            {'code': 0, 'data': {'_sync': True, 'save_as_top_fids': ['13', '14']}},
        ]
        self.assertTrue(self.execute())
        self.assertEqual(self.adapter.save_file.call_count, 3)
        self.assertEqual([call.args[0] for call in self.adapter.save_file.call_args_list],
                         [['2', '3', '4'], ['2'], ['3', '4']])

    def test_backup_cannot_repeat_primary_pending_file_even_with_different_name(self):
        main, backup = self.task['shareurl'], 'https://pan.baidu.com/s/backup'
        alternate = {**self.src, 'files': [self.file('示例节目第8期下.1080p.mkv', '88'),
                                           self.file('示例节目第9期上.mp4', '99')]}
        self.source.side_effect = lambda adapter, drive, url: (
            self.src if url == main else alternate, 'main' if url == main else 'backup', 'session')
        # The provider may have accepted the primary request. Its copy is still absent in a stale listing.
        self.adapter.save_file.side_effect = [TimeoutError, {'code': 0, 'data': {'_sync': True, 'save_as_top_fids': ['9']}}]
        with self.assertRaises(TimeoutError):
            self.execute()
        self.task['shareurl'] = backup
        self.assertTrue(self.execute())
        self.assertEqual([(c.args[0], c.args[3]) for c in self.adapter.save_file.call_args_list],
                         [(['2'], 'main'), (['99'], 'backup')])

    def test_full_requested_range_skips_backup_read_but_one_part_still_needs_check(self):
        self.scope['episodes'] = (8,)
        self.destination.return_value = self.snapshot('示例节目第8期.mp4')
        self.assertFalse(self.execute())
        self.source.assert_not_called()
        self.destination.return_value = self.owned
        self.assertTrue(self.execute())
        self.source.assert_called_once()

    def test_custom_pattern_and_startfid_are_respected(self):
        self.scope['managed_pattern'] = False
        self.assertFalse(self.execute())
        self.task.update(pattern='.*', startfid='absent')
        with self.assertRaises(ValueError):
            self.execute()
        self.adapter.save_file.assert_not_called()

    def test_rename_must_preserve_instalment_and_skips_only_the_ambiguous_leaf(self):
        self.task.update(pattern='.*', replace='fixture')
        self.src['files'].append(self.file('示例节目第9期上.mp4', '9'))
        self.rename.sub.side_effect = lambda p, r, n: '节目片段.mp4' if '8' in n else '第9期上.mp4'
        groups = transfer._plan(self.task, self.scope, self.src, self.owned, self.rename)
        self.assertEqual([(r['save_fid'], r['target_name']) for r in groups[()]], [('9', '第9期上.mp4')])


class SourceHandlesTests(unittest.TestCase):
    def test_baidu_uses_leaf_fs_id_from_selected_directory_only(self):
        adapter = Mock()
        roots = [baidu_row('/节目', directory=True, fid=1), baidu_row('/其他节目第18期.mp4', fid=3)]
        adapter._api_shared_paths.return_value = {'uk': 9, 'shareid': 4, 'file_list': roots}
        adapter._api_list_shared_paths.return_value = {'errno': 0, 'list': [baidu_row('/节目/第8期下.mp4', fid=2)]}
        url = 'https://pan.baidu.com/s/test#list/path=%2F%E8%8A%82%E7%9B%AE'
        source, _, _ = transfer.read_transfer_source(adapter, 'baidu', url)
        self.assertEqual([(f['save_fid'], f['save_token']) for f in source['files']], [('2', '2')])
        self.assertNotIn('save_token', str(scan(adapter, 'baidu', url)))

    def test_quark_uses_the_provider_leaf_token_but_public_response_has_no_handle(self):
        adapter = Mock(BASE_URL='https://example.invalid')
        token = {'code': 0, 'data': {'stoken': 'private-stoken'}}
        files = {'code': 0, 'data': {'list': [{'dir': False, 'size': 42, 'fid': 'file-id',
                 'file_name': '第8期下.mp4', 'share_fid_token': 'PRIVATE'}]}}
        adapter._send_request.side_effect = [reply(token), reply(files), reply(token), reply(files)]
        url = 'https://pan.quark.cn/s/sample'
        source, share_id, stoken = transfer.read_transfer_source(adapter, 'quark', url)
        self.assertEqual((share_id, stoken, source['files'][0]['save_token']), ('sample','private-stoken','PRIVATE'))
        self.assertNotIn('save_fid', str(scan(adapter, 'quark', url)))


class EngineEntryTests(unittest.TestCase):
    def test_baidu_distinguishes_preflight_exception_from_unknown_write_response(self):
        vendor = Path(__file__).resolve().parents[1] / 'vendor' / 'cloud-auto-save'
        sys.path.insert(0, str(vendor))
        self.addCleanup(sys.path.remove, str(vendor))
        from adapters.baidu_adapter import BaiduAdapter
        adapter = BaiduAdapter()
        adapter._session = Mock()
        adapter._resolve_fid_to_path = Mock(return_value='/target')
        adapter.ls_dir = Mock(return_value={'code': 0, 'data': {'list': []}})
        adapter._api_shared_paths = Mock(side_effect=TimeoutError)
        adapter._api_transfer_shared_paths = Mock(side_effect=TimeoutError)
        args = (['10'], ['10'], '/target', 'share', 'share:')
        self.assertIs(adapter.save_file(*args).get('_not_submitted'), True)
        adapter._api_transfer_shared_paths.assert_not_called()
        adapter._api_shared_paths.side_effect = None
        adapter._api_shared_paths.return_value = {'uk': 1, 'shareid': 2}
        self.assertNotIn('_not_submitted', adapter.save_file(*args))
        adapter._api_transfer_shared_paths.assert_called_once()

    def test_provider_write_does_not_follow_redirects(self):
        vendor = Path(__file__).resolve().parents[1] / 'vendor' / 'cloud-auto-save'
        sys.path.insert(0, str(vendor))
        self.addCleanup(sys.path.remove, str(vendor))
        from adapters.baidu_adapter import BaiduAdapter
        from adapters.quark_adapter import QuarkAdapter
        for status in (307, 308):
            with self.subTest(status=status):
                quark = QuarkAdapter()
                quark._send_request = Mock(return_value=Mock(status_code=status))
                self.assertNotEqual(quark.save_file(['id'], ['token'], 'target', 'share', 'stoken')['code'], 0)
                self.assertIs(quark._send_request.call_args.kwargs['allow_redirects'], False)
                self.assertEqual(quark._send_request.call_count, 1)
                baidu = BaiduAdapter()
                baidu._request = Mock(return_value=Mock(status_code=status))
                with self.assertRaises(ValueError):
                    baidu._api_transfer_shared_paths('/dest', [10], 20, 30, 'token', 'https://example.invalid')
                self.assertIs(baidu._request.call_args.kwargs['allow_redirects'], False)
                self.assertEqual(baidu._request.call_count, 1)

    def test_quark_save_normalizes_status_only_response_and_sends_full_save_contract(self):
        vendor = Path(__file__).resolve().parents[1] / 'vendor' / 'cloud-auto-save'
        sys.path.insert(0, str(vendor))
        self.addCleanup(sys.path.remove, str(vendor))
        from adapters.quark_adapter import QuarkAdapter

        response = Mock(status_code=200)
        response.json.return_value = {'status': 200, 'data': {'task_id': 'task-1'}}
        quark = QuarkAdapter()
        quark._send_request = Mock(return_value=response)

        result = quark.save_file(['fid'], ['token'], 'target', 'share', 'stoken')

        self.assertEqual(result['code'], 0)
        request = quark._send_request.call_args
        self.assertEqual(request.kwargs['json']['pdir_save_all'], False)
        self.assertEqual(request.kwargs['json']['exclude_fids'], [])
        self.assertIs(request.kwargs['allow_redirects'], False)

        token_response = Mock(status_code=200)
        token_response.json.return_value = {'status': 200, 'code': 0, 'data': {'stoken': 'stoken'}}
        quark._send_request = Mock(return_value=token_response)
        self.assertEqual(quark.get_stoken('share', '')['data']['stoken'], 'stoken')
        self.assertIs(quark._send_request.call_args.kwargs['json']['support_visit_limit_private_share'], True)

        legacy = importlib.import_module('quark_auto_save')
        legacy_response = Mock(status_code=200)
        legacy_response.json.return_value = {'status': 200, 'data': {'task_id': 'task-1'}}
        legacy_quark = legacy.Quark()
        legacy_quark._send_request = Mock(return_value=legacy_response)
        self.assertEqual(legacy_quark.save_file(['fid'], ['token'], 'target', 'share', 'stoken')['code'], 0)
        legacy_request = legacy_quark._send_request.call_args
        self.assertEqual(legacy_request.kwargs['json']['pdir_save_all'], False)
        self.assertEqual(legacy_request.kwargs['json']['exclude_fids'], [])
        self.assertIs(legacy_request.kwargs['allow_redirects'], False)

        token_response.json.return_value = {'status': 200, 'data': {'stoken': 'status-only'}}
        self.assertEqual(quark.get_stoken('share', '')['code'], 0)

    def test_quark_save_and_query_return_explicit_errors_for_unusable_responses(self):
        vendor = Path(__file__).resolve().parents[1] / 'vendor' / 'cloud-auto-save'
        sys.path.insert(0, str(vendor))
        self.addCleanup(sys.path.remove, str(vendor))
        from adapters.quark_adapter import QuarkAdapter

        save_response = Mock(status_code=200)
        save_response.json.side_effect = ValueError('html')
        quark = QuarkAdapter()
        quark._send_request = Mock(return_value=save_response)
        result = quark.save_file(['fid'], ['token'], 'target', 'share', 'stoken')
        self.assertNotEqual(result['code'], 0)
        self.assertIn('无法解析', result['message'])

        query_response = Mock(status_code=200)
        query_response.json.return_value = {'status': 200, 'data': {'status': 2}}
        quark._send_request = Mock(return_value=query_response)
        result = quark.query_task('task-1')
        self.assertEqual(result['code'], 0)

        query_response.json.return_value = {'status': 200, 'data': {}}
        result = quark.query_task('task-1')
        self.assertNotEqual(result['code'], 0)
        self.assertIn('缺少', result['message'])

        query_response.json.return_value = {'status': 200, 'data': {'status': 3, 'fail_msg': 'provider rejected'}}
        result = quark.query_task('task-1')
        self.assertNotEqual(result['code'], 0)
        self.assertEqual(result['message'], 'provider rejected')

    def test_regular_and_registered_engine_runs_share_the_guard_before_legacy_bulk_save(self):
        vendor = Path(__file__).resolve().parents[1] / 'vendor' / 'cloud-auto-save'
        sys.path.insert(0, str(vendor))
        self.addCleanup(sys.path.remove, str(vendor))
        engine = importlib.import_module('quark_auto_save')
        task = {'account_name': 'fixture', 'taskname': '节目', 'shareurl': 'https://pan.quark.cn/s/test'}
        a = Mock(DRIVE_TYPE='quark')
        with patch.object(engine, '_registration_transfer', return_value=False) as guard:
            self.assertFalse(engine.do_save_task_with_adapter(a, task, 'fixture'))
            guard.assert_called_once_with(a, task, 'fixture', None)
            a.get_detail.assert_not_called()
            a.get_stoken.assert_not_called()
            self.assertFalse(engine.Quark.do_save_task(a, task))
            self.assertEqual(guard.call_count, 2)
