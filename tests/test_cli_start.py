import io
import os
import unittest
from unittest.mock import patch

from film_share.cli import main


class IntegratedStartTests(unittest.TestCase):
    def test_no_command_starts_integrated_service(self):
        with patch('film_share.bundle.run_bundle', return_value=17) as run:
            self.assertEqual(main([]), 17)
        run.assert_called_once_with('127.0.0.1', 18679, 'data')

    def test_start_is_bundle_alias(self):
        with patch('film_share.bundle.run_bundle', return_value=17) as run:
            self.assertEqual(main(['start', '--port', '18681', '--data-dir', 'fixture-data']), 17)
        run.assert_called_once_with('127.0.0.1', 18681, 'fixture-data')

    def test_serve_requires_explicit_external_mode_before_opening_data(self):
        with patch.dict(os.environ, {}, clear=True), patch('film_share.web_server.serve') as serve, patch('sys.stderr', new_callable=io.StringIO) as error:
            self.assertEqual(main(['serve']), 2)
        serve.assert_not_called()
        self.assertIn('start', error.getvalue())
        self.assertIn('--external-cas', error.getvalue())

    def test_explicit_external_mode_still_supports_existing_service(self):
        with patch.dict(os.environ, {}, clear=True), patch('film_share.web_server.serve') as serve:
            self.assertEqual(main(['serve', '--external-cas', '--port', '18681', '--data-dir', 'external-data']), 0)
        serve.assert_called_once_with('127.0.0.1', 18681, 'external-data')

    def test_supervised_internal_web_child_can_still_start(self):
        with patch.dict(os.environ, {'BINDING_ENGINE_FILE': 'private-credentials.json'}), patch('film_share.web_server.serve') as serve:
            self.assertEqual(main(['serve', '--data-dir', 'fixture-data']), 0)
        serve.assert_called_once_with('127.0.0.1', 18679, 'fixture-data')

    def test_external_mode_rejects_conflicting_internal_engine_environment(self):
        with patch.dict(os.environ, {'BINDING_ENGINE_FILE': 'private-credentials.json'}), patch('film_share.web_server.serve') as serve, patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(main(['serve', '--external-cas']), 2)
        serve.assert_not_called()


if __name__ == '__main__':
    unittest.main()
