import tempfile
import unittest
from unittest.mock import patch

from film_share.web_services import WebApp


class WorkAssociationsApiTests(unittest.TestCase):
    def test_work_associations_projects_existing_records_without_secrets(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            app = WebApp(directory)
            self.addCleanup(app.deliveries.close)
            work_key = 'work:' + 'a' * 24
            resource = {
                'id': 7, 'work_key': work_key, 'title': '登记片名', 'year': 2026, 'season': 1,
                'baidu_url': '', 'quark_url': 'https://pan.quark.cn/s/source',
                'quark_folder': '登记片名', 'baidu_folder': '',
            }
            task = {
                'task_index': 2, 'task_key': 'current-task', 'name': '登记片名',
                'drive': 'quark', 'account': 'q', 'source_url': resource['quark_url'],
                'save_path': '/影视/登记片名',
            }
            with patch.object(app, 'service_id', return_value='service'), \
                 patch.object(app.resources, 'candidates', return_value=[resource]), \
                 patch.object(app.transfer_links, 'associations', return_value={'work_key': work_key, 'tasks': [task]}), \
                 patch.object(app.followups, 'state', return_value={'active': [{'id': 3, 'work_key': work_key, 'title': '登记片名', 'drive': 'quark', 'account': 'q', 'path': '/影视/登记片名', 'status': 'active'}], 'completed': [], 'events': []}), \
                 patch.object(app.update_notifications, 'state', return_value={'works': [], 'subscriptions': [], 'batches': []}):
                result = app.work_associations(work_key)
            self.assertEqual(result['work_key'], work_key)
            self.assertEqual(result['resources'][0]['id'], 7)
            self.assertEqual(result['tasks'][0]['task_key'], 'current-task')
            self.assertEqual(result['followups'][0]['id'], 3)
            self.assertNotIn('cookie', repr(result))
            self.assertNotIn('token', repr(result))


if __name__ == '__main__':
    unittest.main()
