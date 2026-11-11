import tempfile
import unittest
from unittest.mock import patch

from film_share.web_services import WebApp


class FollowupAssociationTests(unittest.TestCase):
    def test_resource_scoped_tasks_select_only_one_exact_candidate(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            app = WebApp(directory)
            self.addCleanup(app.deliveries.close)
            resource = {'id': 3, 'work_key': 'work:' + 'b' * 24}
            task = {'index': 4, 'task_key': 'task-4', 'name': '示例', 'account': 'q', 'path': '/影视/示例'}
            with patch.object(app.followups, 'tasks', return_value={'supported': True, 'tasks': [task]}), \
                 patch.object(app.resources, 'get', return_value=resource), \
                 patch.object(app, '_work_task_candidates', return_value=[{**task, 'needs_review': False}]):
                result = app.followup_tasks(3)
            self.assertEqual(result['selected']['task_key'], 'task-4')
            self.assertFalse(result['needs_review'])

    def test_resource_scoped_tasks_marks_multiple_exact_candidates_for_review(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            app = WebApp(directory)
            self.addCleanup(app.deliveries.close)
            resource = {'id': 3, 'work_key': 'work:' + 'b' * 24}
            tasks = [
                {'index': 4, 'task_key': 'task-4', 'name': '示例', 'account': 'q', 'path': '/影视/示例'},
                {'index': 5, 'task_key': 'task-5', 'name': '示例备份', 'account': 'q', 'path': '/影视/示例-备份'},
            ]
            with patch.object(app.followups, 'tasks', return_value={'supported': True, 'tasks': tasks}), \
                 patch.object(app.resources, 'get', return_value=resource), \
                 patch.object(app, '_work_task_candidates', return_value=[{**item, 'needs_review': True} for item in tasks]):
                result = app.followup_tasks(3)
            self.assertIsNone(result['selected'])
            self.assertTrue(result['needs_review'])
            self.assertEqual(len(result['candidates']), 2)


if __name__ == '__main__':
    unittest.main()
