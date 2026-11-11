import tempfile
import unittest
from unittest.mock import patch

from film_share.web_services import WebApp


class NotificationAssociationTests(unittest.TestCase):
    def test_state_projects_cached_own_links_without_creating_shares(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            app = WebApp(directory)
            self.addCleanup(app.deliveries.close)
            state = {'works': [{'work_key': 'work:' + 'c' * 24, 'title': '示例'}],
                     'subscriptions': [{'work_key': 'work:' + 'c' * 24, 'enabled': False}],
                     'batches': [], 'poll_seconds': 60}
            with patch.object(app.update_notifications, 'state', return_value=state), \
                 patch.object(app, '_cached_work_links', return_value={'quark': 'https://pan.quark.cn/s/own'}):
                result = app.update_notification_state()
            self.assertEqual(result['works'][0]['verified_links']['quark'], 'https://pan.quark.cn/s/own')
            self.assertEqual(result['subscriptions'][0]['verified_links']['quark'], 'https://pan.quark.cn/s/own')
            self.assertEqual(result['works'][0]['link_source'], '作品仓库已保存并核实的自有分享')


if __name__ == '__main__':
    unittest.main()
