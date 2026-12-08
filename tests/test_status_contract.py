import unittest

from film_share.status_contract import CONTRACT_VERSION, attach, describe


class StatusContractTests(unittest.TestCase):
    def test_unknown_exposes_reconciliation_action(self):
        state = describe('delivery', 'unknown', message='结果待核对')
        self.assertEqual(state, {
            'version': CONTRACT_VERSION,
            'domain': 'delivery',
            'status': 'unknown',
            'needs_review': True,
            'actions': ['reconcile'],
            'message': '结果待核对',
            'error_code': '',
        })

    def test_attach_preserves_existing_fields_and_is_additive(self):
        row = attach({'id': 7, 'status': 'failed', 'last_error': '窗口未找到'},
                     'delivery', message_key='last_error')
        self.assertEqual(row['id'], 7)
        self.assertEqual(row['last_error'], '窗口未找到')
        self.assertEqual(row['state']['actions'], ['retry'])
        self.assertTrue(row['state']['needs_review'] is False)

    def test_unknown_domain_has_no_unsafe_implicit_action(self):
        state = describe('other', 'failed')
        self.assertEqual(state['actions'], [])
        self.assertFalse(state['needs_review'])


if __name__ == '__main__':
    unittest.main()
