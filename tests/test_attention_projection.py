import unittest

from film_share.web_services import WebApp


class AttentionProjectionTests(unittest.TestCase):
    def test_aggregates_cross_module_blockers_without_private_fields(self):
        result = WebApp._attention_projection(
            transfers=[{'work_key': 'work:one', 'status': 'unknown', 'error_message': '结果不明',
                        'save_path': '/private/path'}],
            transfer_runs=[{'id': 12, 'work_key': 'work:two', 'status': 'failed',
                            'error_message': '来源链接失效', 'source_url': 'https://private.example'}],
            engine_runs=[{'id': 18, 'status': 'unknown', 'error_message': '输出连接中断',
                          'log_tail': 'private-details'}],
            delivery=[{'id': 4, 'status': 'failed', 'last_error': '发送失败', 'text': 'secret'}],
            followups={'active': [{'work_key': 'work:one', 'status': 'waiting_source', 'message': '补源'}]},
            notifications={'subscriptions': [{'work_key': 'work:one', 'status': 'needs_review', 'message': '核对'}]},
            remote={'accounts': [{'status': 'auth_required', 'account': '百度'}]},
            sender={'paired': True, 'online': False},
            repairs=[{'id': 7, 'work_key': 'work:one', 'status': 'pending_links', 'last_error': '关联'}],
        )
        self.assertEqual(result['summary']['total'], 9)
        self.assertTrue(result['summary']['has_bad'])
        self.assertTrue(result['summary']['has_blockers'])
        self.assertEqual(result['summary']['by_domain']['transfer'], 3)
        self.assertTrue(all(row['severity'] in {'bad', 'warning', 'info'} for row in result['items']))
        self.assertTrue(all('save_path' not in row and 'text' not in row for row in result['items']))
        transfer_items = [row for row in result['items'] if row['domain'] == 'transfer']
        self.assertTrue(all(row['path'] == 'transfer/tasks' for row in transfer_items))
        self.assertTrue(all(row['title'] for row in transfer_items))
        self.assertNotIn('private-details', str(result['items']))
        self.assertEqual({row['action'] for row in result['items']}, {'reconcile', 'retry', 'search_source', 'review', 'reconnect', 'check'})

    def test_empty_inputs_have_stable_empty_summary(self):
        result = WebApp._attention_projection()
        self.assertEqual(result, {'items': [], 'summary': {
            'total': 0, 'by_domain': {}, 'by_severity': {}, 'has_bad': False,
            'has_blockers': False}})


if __name__ == '__main__':
    unittest.main()
