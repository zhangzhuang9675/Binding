import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class BrowserLauncherTests(unittest.TestCase):
    def test_occupied_debug_port_never_launches_browser(self):
        import socket
        from film_share.xiaohongshu_browser import open_browser
        with socket.socket() as occupied, tempfile.TemporaryDirectory() as temporary:
            occupied.bind(('127.0.0.1', 0))
            occupied.listen()
            with patch('film_share.xiaohongshu_browser._launch', side_effect=AssertionError('browser started')):
                with self.assertRaisesRegex(ValueError, '端口'):
                    open_browser(Path(temporary)/'profile', occupied.getsockname()[1])
            self.assertFalse((Path(temporary)/'profile').exists())

    def test_invalid_port_does_not_create_profile(self):
        from film_share.xiaohongshu_browser import open_browser
        with tempfile.TemporaryDirectory() as temporary:
            profile=Path(temporary)/'profile'
            for port in (0, 65536, True):
                with self.subTest(port=port), self.assertRaises(ValueError):
                    open_browser(profile, port)
            self.assertFalse(profile.exists())
