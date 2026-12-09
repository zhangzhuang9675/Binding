import os
import tempfile
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(os.getenv('BINDING_TEST_BROWSER') == '1', 'opt-in local authentication DOM checks')
class SessionProbeDOMTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        self.runtime = sync_playwright().start()
        self.addCleanup(self.runtime.stop)
        self.browser = self.runtime.chromium.launch(channel='chrome', headless=True)
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page()

    def check(self, markup):
        from film_share.xiaohongshu_session import XiaohongshuSessionProbe
        self.page.set_content(markup + '<div id="draft" contenteditable="true">private fictional draft</div><script>window.clicks=0;document.onclick=()=>window.clicks++</script>')
        probe = XiaohongshuSessionProbe({'cdp_url': 'http://127.0.0.1:18781'})
        with patch.object(probe, '_open', return_value=self.page):
            result = probe.check()
        self.assertEqual(self.page.locator('#draft').inner_text(), 'private fictional draft')
        self.assertEqual(self.page.evaluate('window.clicks'), 0)
        self.assertNotIn('private fictional draft', str(result))
        return result

    def test_only_self_navigation_is_positive_login_evidence(self):
        self.assertEqual(self.check('<a class="bottom-channel" href="/user/profile/fictional-self">我</a>')['status'], 'logged_in')
        self.assertEqual(self.check('<a href="/user/profile/fictional-other">Another user</a>')['status'], 'check_error')

    def test_chat_layout_with_hidden_self_navigation_can_prove_login_without_reading_draft(self):
        self.assertEqual(self.check('<a class="bottom-channel" href="/user/profile/self" hidden>我</a><div class="xhs-im-chat-window__header-name">Fictional group</div><div class="xhs-im-input-bar-editor" contenteditable="true"></div>')['status'], 'logged_in')
        self.assertEqual(self.check('<div class="xhs-im-input-bar-editor" contenteditable="true"></div>')['status'], 'check_error')
        self.assertEqual(self.check('<a class="bottom-channel" href="/user/profile/self" hidden>我</a>')['status'], 'check_error')

    def test_stale_configured_page_falls_back_to_existing_auth_page(self):
        from film_share.xiaohongshu_session import XiaohongshuSessionProbe
        stale = self.browser.new_page()
        active = self.browser.new_page()
        self.addCleanup(stale.close)
        self.addCleanup(active.close)
        stale.set_content('<div class="notification-page">fictional notification</div>')
        active.set_content('<div class="xhs-im-chat-window__header-name">fictional group</div><div class="xhs-im-input-bar-editor" contenteditable="true"></div>')
        probe = XiaohongshuSessionProbe({'cdp_url': 'http://127.0.0.1:18781'})
        self.assertIs(probe._select_auth_page([stale, active]), active)

    def test_login_requirement_verification_and_conflicting_markers_are_distinct(self):
        for markup, expected in [
            ('<div class="login-container">登录</div>', 'logged_out'),
            ('<div id="captcha-verify-container">验证</div>', 'verification_required'),
            ('<a class="bottom-channel" href="/user/profile/self">我</a><div class="login-container">登录</div>', 'check_error'),
            ('<div class="login-container" hidden>登录</div>', 'check_error'),
        ]:
            with self.subTest(expected=expected):
                self.assertEqual(self.check(markup)['status'], expected)


class SessionProbeConnectionTests(unittest.TestCase):
    def test_cdp_handshake_eof_fails_immediately(self):
        from film_share.xiaohongshu_session import XiaohongshuSessionProbe
        class Socket:
            def sendall(self, _value):
                pass
            def recv(self, _size):
                if not hasattr(self, 'called'):
                    self.called = True
                    return b''
                raise AssertionError('EOF was read more than once')
            def close(self):
                pass
        sock = Socket()
        with patch('film_share.xiaohongshu_session.socket.create_connection', return_value=sock):
            with self.assertRaisesRegex(OSError, '关闭'):
                XiaohongshuSessionProbe._cdp_eval(
                    'ws://127.0.0.1:18781/devtools/page/1', '({})')

    @unittest.skipUnless(importlib.util.find_spec('playwright') is not None,
                         'Playwright is required for browser safety checks')
    def test_probe_without_dedicated_profile_never_connects_to_browser(self):
        from film_share.xiaohongshu_session import XiaohongshuSessionProbe
        probe = XiaohongshuSessionProbe({'cdp_url': 'http://127.0.0.1:18781'})
        with patch('playwright.sync_api.sync_playwright', side_effect=AssertionError('unowned browser')):
            with self.assertRaises(ValueError):
                probe._open()

    def test_profile_identity_ignores_renderer_processes(self):
        from film_share.xiaohongshu_browser import _profile_matches
        with tempfile.TemporaryDirectory() as temporary:
            profile = Path(temporary) / 'xhs-profile'
            args = ['chrome', '--remote-debugging-port=18781', f'--user-data-dir={profile}']
            with patch('film_share.xiaohongshu_browser._browser_arguments', return_value=[args, [*args, '--type=renderer']]):
                self.assertTrue(_profile_matches(profile, 18781))

    def test_unconfigured_and_unreachable_do_not_claim_login_expiry(self):
        from film_share.xiaohongshu_session import XiaohongshuSessionProbe
        self.assertEqual(XiaohongshuSessionProbe({}).check()['status'], 'not_configured')
        probe = XiaohongshuSessionProbe({'cdp_url': 'http://127.0.0.1:18781'})
        with patch.object(probe, '_open', side_effect=ConnectionError('private detail')), patch.object(probe, '_direct_check', return_value=None):
            self.assertEqual(probe.check(), {'status': 'browser_closed', 'calibrated': False})

    def test_page_probe_connection_refused_is_browser_closed(self):
        from film_share.xiaohongshu_session import XiaohongshuSessionProbe
        probe = XiaohongshuSessionProbe({
            'cdp_url': 'http://127.0.0.1:18781',
            'profile_dir': 'C:/xhs-profile',
        })
        with patch('film_share.xiaohongshu_browser._debug_pages', side_effect=ConnectionRefusedError()), \
             patch.object(probe, '_open', side_effect=ConnectionError('closed')):
            self.assertEqual(probe.check(), {'status': 'browser_closed', 'calibrated': False})

    def test_page_probe_invalid_endpoint_falls_back_without_raising(self):
        from film_share.xiaohongshu_session import XiaohongshuSessionProbe
        probe = XiaohongshuSessionProbe({
            'cdp_url': 'not-a-local-cdp-endpoint',
            'profile_dir': 'C:/xhs-profile',
        })
        with patch.object(probe, '_open', side_effect=ConnectionError('closed')):
            self.assertEqual(probe.check(), {'status': 'browser_closed', 'calibrated': False})

    def test_page_probe_rejects_a_different_chrome_profile(self):
        from film_share.xiaohongshu_session import XiaohongshuSessionProbe
        probe = XiaohongshuSessionProbe({
            'cdp_url': 'http://127.0.0.1:18781',
            'profile_dir': 'C:/xhs-profile',
        })
        page = {'type': 'page', 'url': 'https://www.xiaohongshu.com/explore',
                'webSocketDebuggerUrl': 'ws://127.0.0.1:18781/devtools/page/1'}
        with patch('film_share.xiaohongshu_browser._profile_matches', return_value=False), \
             patch('film_share.xiaohongshu_browser._debug_pages', return_value=[page]), \
             patch.object(probe, '_cdp_eval', return_value={'signed_in': True, 'signed_out': False, 'captcha': False}):
            self.assertIsNone(probe._direct_check(False))

    def test_page_cdp_flags_are_classified_without_page_content(self):
        from film_share.xiaohongshu_session import XiaohongshuSessionProbe
        self.assertEqual(XiaohongshuSessionProbe._classify_flags({'signed_in': True, 'signed_out': False, 'captcha': False}), 'logged_in')
        self.assertEqual(XiaohongshuSessionProbe._classify_flags({'signed_in': False, 'signed_out': True, 'captcha': False}), 'logged_out')
        self.assertEqual(XiaohongshuSessionProbe._classify_flags({'signed_in': False, 'signed_out': False, 'captcha': True}), 'verification_required')
        self.assertEqual(XiaohongshuSessionProbe._classify_flags({'signed_in': True, 'signed_out': True, 'captcha': False}), 'check_error')

    def test_login_reuses_only_recognizable_xhs_debug_endpoint(self):
        from film_share.xiaohongshu_browser import ensure_browser
        with tempfile.TemporaryDirectory() as temporary:
            profile = Path(temporary) / 'xhs-profile'
            with patch('film_share.xiaohongshu_browser._debug_pages', return_value=[{'type': 'page', 'url': 'https://www.xiaohongshu.com/'}]), patch('film_share.xiaohongshu_browser._profile_matches', return_value=True, create=True), patch('film_share.xiaohongshu_browser.open_browser', side_effect=AssertionError('duplicate browser')):
                ensure_browser(profile, 18781)
            with patch('film_share.xiaohongshu_browser._debug_pages', return_value=[{'type': 'page', 'url': 'https://example.com/'}]):
                with self.assertRaises(ValueError):
                    ensure_browser(profile, 18781)

    def test_another_profile_with_xhs_open_is_not_reused(self):
        from film_share.xiaohongshu_browser import ensure_browser
        with tempfile.TemporaryDirectory() as temporary, patch('film_share.xiaohongshu_browser._debug_pages', return_value=[{'type': 'page', 'url': 'https://www.xiaohongshu.com/'}]), patch('film_share.xiaohongshu_browser._profile_matches', return_value=False, create=True):
            with self.assertRaises(ValueError):
                ensure_browser(Path(temporary) / 'xhs-profile', 18781)
