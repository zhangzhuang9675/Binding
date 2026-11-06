import unittest
from unittest.mock import patch

from film_share.cli import main


class IntegratedStartTests(unittest.TestCase):
    def test_start_is_bundle_alias(self):
        with patch('film_share.bundle.run_bundle', return_value=17) as run:
            self.assertEqual(main(['start', '--port', '18681', '--data-dir', 'fixture-data']), 17)
        run.assert_called_once_with('127.0.0.1', 18681, 'fixture-data')


if __name__ == '__main__':
    unittest.main()
