"""Preview combines existing shares only when current formal titles agree."""
from datetime import datetime, timezone
import tempfile
import unittest
from unittest.mock import patch

from film_share.models import Drive, Folder
from film_share.web_services import WebApp


class CatalogSharePreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = WebApp(self.temp.name)
        self.addCleanup(self.app.deliveries.close)
        self.app.save_settings({'cas_base_url': 'http://fixture', 'cas_token': 'fixture'})
        self.b = Folder(Drive.BAIDU, 'b', 'b1', '百-度-变-体', '/百-度-变-体')
        self.q = Folder(Drive.QUARK, 'q', 'q1', '夸克别名', '/夸克别名')
        self.other = Folder(Drive.QUARK, 'q', 'q2', '相近片名', '/相近片名')
        self.folders = [self.b, self.q, self.other]
        self.accounts = [{'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True},
                         {'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True}]
        for folder in (self.b, self.q):
            self.app.catalog_titles.save(self.app.service_id(), folder, '正式片名', 0)
        self.app.catalog_titles.save(self.app.service_id(), self.other, '正式片名第二季', 0)
        self.available = {'b1': 'https://pan.baidu.com/s/mine?pwd=1234',
                          'q1': 'https://pan.quark.cn/s/mine'}
        self.after_lookup = None
        for p in [patch.object(self.app.remote, 'state', side_effect=lambda _: {'accounts': self.accounts}),
                  patch.object(self.app.remote, 'folders', side_effect=lambda _: list(self.folders)),
                  patch.object(self.app.remote, 'validate_account', return_value='a' * 64)]:
            p.start(); self.addCleanup(p.stop)
        p = patch.object(self.app.own_shares, 'permanent', side_effect=self.lookup)
        self.lookup_mock = p.start(); self.addCleanup(p.stop)
        self.target = {key: getattr(self.b, key) for key in ('drive', 'account', 'folder_id', 'path')}

    def lookup(self, service, account, drive, path, folder_id, **kwargs):
        if self.after_lookup:
            callback, self.after_lookup = self.after_lookup, None
            callback()
        if folder_id not in self.available:
            return {'state': 'not_shared', 'reason': '没有已有永久分享链接'}
        value = self.available[folder_id]
        if isinstance(value, Exception):
            raise value
        return {'state': 'verified', 'permanent': True, 'url': value,
                'verified_at': datetime.now(timezone.utc).isoformat()}

    def preview(self):
        return self.app.catalog_share_preview(self.target)

    def test_single_platform_omits_missing_platform_and_never_requests_creation(self):
        del self.available['q1']
        result = self.preview()
        self.assertIn('《正式片名》', result['text'])
        self.assertIn('百度网盘：', result['text'])
        self.assertNotIn('夸克', result['text'])
        self.assertEqual([row['drive'] for row in result['links']], ['baidu'])
        self.assertTrue(all(call.kwargs.get('existing_only') is True for call in self.lookup_mock.call_args_list))
        self.assertEqual(self.app.deliveries.list(), [])

    def test_exact_formal_title_merges_both_drives_even_with_different_raw_names(self):
        result = self.preview()
        self.assertEqual({row['drive'] for row in result['links']}, {'baidu', 'quark'})
        self.assertTrue(all(row['formal_title'] == '正式片名' for row in result['links']))
        self.assertIn(self.available['b1'], result['text'])
        self.assertIn(self.available['q1'], result['text'])
        self.assertNotIn(self.b.name, result['text'])
        self.assertNotIn(self.q.name, result['text'])
        self.assertEqual({call.kwargs['folder_id'] for call in self.lookup_mock.call_args_list}, {'b1', 'q1'})

    def test_selected_directory_without_share_can_use_matching_other_drive(self):
        del self.available['b1']
        result = self.preview()
        self.assertNotIn('百度', result['text'])
        self.assertIn('夸克网盘：', result['text'])
        self.assertEqual([row['drive'] for row in result['links']], ['quark'])

    def test_duplicate_existing_url_is_included_once(self):
        duplicate = Folder(Drive.BAIDU, 'b', 'b2', '另一个同名目录', '/另一个同名目录')
        self.folders.append(duplicate)
        self.app.catalog_titles.save(self.app.service_id(), duplicate, '正式片名', 0)
        self.available['b2'] = self.available['b1']
        result = self.preview()
        self.assertEqual(result['text'].count(self.available['b1']), 1)
        self.assertEqual(len(result['links']), 2)

    def test_other_formal_title_and_unlinked_accounts_are_not_combined(self):
        self.available['q2'] = 'https://pan.quark.cn/s/wrong-work'
        self.accounts[1]['linked'] = False
        result = self.preview()
        self.assertNotIn('夸克', result['text'])
        self.assertEqual(self.lookup_mock.call_count, 1)
        self.assertEqual(result['links'][0]['folder_id'], 'b1')

    def test_all_missing_is_explicit_failure_without_copyable_text(self):
        self.available.clear()
        with self.assertRaisesRegex(ValueError, '已有.*分享链接'):
            self.preview()
        self.assertEqual(self.app.deliveries.list(), [])
        self.assertTrue(all(call.kwargs.get('existing_only') is True for call in self.lookup_mock.call_args_list))

    def test_selected_title_changed_during_lookup_must_regenerate(self):
        self.after_lookup = lambda: self.app.catalog_titles.save(self.app.service_id(), self.b, '更新后的片名', 1)
        with self.assertRaisesRegex(ValueError, '片名.*变化|片名.*修改'):
            self.preview()

    def test_peer_title_changed_during_lookup_is_excluded(self):
        self.after_lookup = lambda: self.app.catalog_titles.save(self.app.service_id(), self.q, '其他作品', 1)
        result = self.preview()
        self.assertNotIn('夸克', result['text'])
        self.assertEqual(len(result['links']), 1)

    def test_unavailable_peer_shows_reason_without_empty_platform_or_wrong_url(self):
        self.available['q1'] = ValueError('网盘正在运行，请稍后重试')
        result = self.preview()
        self.assertNotIn('夸克', result['text'])
        self.assertTrue(any('请稍后重试' in reason for reason in result['warnings']))
        self.assertFalse(result['sent'])

    def test_mixed_template_line_cannot_leave_empty_labels_or_drop_available_url(self):
        self.app.save_settings({'message_template': '{title}：百度 {baidu_url} / 夸克 {quark_url}\n欢迎收藏'})
        del self.available['q1']
        result = self.preview()
        self.assertIn('正式片名', result['text'])
        self.assertIn('欢迎收藏', result['text'])
        self.assertIn(self.available['b1'], result['text'])
        self.assertNotIn('夸克', result['text'])

    def test_cached_links_still_use_current_matching_formal_titles(self):
        self.preview()
        self.lookup_mock.reset_mock()
        self.app.catalog_titles.save(self.app.service_id(), self.b, '新的统一片名', 1)
        self.app.catalog_titles.save(self.app.service_id(), self.q, '新的统一片名', 1)
        result = self.preview()
        self.assertIn('《新的统一片名》', result['text'])
        self.assertEqual(len(result['links']), 2)
        self.assertTrue(result['links_verified'])
        self.assertFalse(result['links_verified_online'])
        self.assertTrue(all(row['cached'] for row in result['links']))
        self.lookup_mock.assert_not_called()

    def test_long_saved_links_are_reused_in_message_until_manual_directory_refresh(self):
        now = [1000000.0]
        self.app.catalog_shares.clock = lambda: now[0]
        first = self.preview()
        self.assertTrue(first['links_verified_online'])
        now[0] += 366 * 86400
        self.available['b1'] = 'https://pan.baidu.com/s/replaced-on-drive'
        self.available.pop('q1')
        self.lookup_mock.reset_mock()
        saved = self.preview()
        self.assertEqual(saved['text'], first['text'])
        self.lookup_mock.assert_not_called()
        self.app.catalog_share_refresh({})
        updated = self.preview()
        self.assertIn(self.available['b1'], updated['text'])
        self.assertNotIn('夸克', updated['text'])
        self.assertTrue(updated['links_verified_online'])
        self.assertTrue(all(call.kwargs.get('existing_only') is True for call in self.lookup_mock.call_args_list))


if __name__ == '__main__':
    unittest.main()
