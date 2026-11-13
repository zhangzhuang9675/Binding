"""Read authentication UI only, never cookies, chat text or input drafts."""
import re
from pathlib import Path
from urllib.parse import urlsplit

from .sender_transport import normalize_base_url


class XiaohongshuSessionProbe:
    def __init__(self, config):
        self.config = config
        self.runtime = None

    def _open(self):
        from playwright.sync_api import sync_playwright
        endpoint = normalize_base_url(self.config['cdp_url'])
        if not self.config.get('profile_dir'):
            raise ValueError('尚未配置小红书专用浏览器资料目录')
        from .xiaohongshu_browser import _profile_matches
        if not _profile_matches(self.config['profile_dir'], urlsplit(endpoint).port or 18781):
            raise ValueError('小红书专用浏览器资料目录不匹配')
        self.runtime = sync_playwright().start()
        browser = self.runtime.chromium.connect_over_cdp(endpoint, timeout=5000)
        pages = [page for context in browser.contexts for page in context.pages
                 if urlsplit(page.url).scheme == 'https' and urlsplit(page.url).hostname == 'www.xiaohongshu.com']
        if not pages:
            return None
        # Prefer the configured conversation. If it was closed or its URL
        # changed, inspect another existing XHS page with a visible auth marker
        # instead of treating an unrelated notification page as a failure.
        configured = next((page for page in pages if page.url == self.config.get('page_url')), None)
        if configured is not None:
            return configured
        return self._select_auth_page(pages) or pages[0]

    def _close(self):
        if self.runtime:
            try:
                self.runtime.stop()
            finally:
                self.runtime = None

    @staticmethod
    def _visible(locator):
        return any(locator.nth(index).is_visible() for index in range(min(locator.count(), 30)))

    def _select_auth_page(self, pages):
        """Pick an existing page using authentication UI properties only."""
        for page in pages:
            try:
                self_nav = self._visible(page.locator('a.bottom-channel[href^="/user/profile/"]').filter(
                    has_text=re.compile(r'^\s*我\s*$')))
                signed_out = self._visible(page.locator('.login-container')) or self._visible(
                    page.get_by_role('button', name=re.compile(r'^(登录|立即登录)$')))
                chat = self._visible(page.locator('.xhs-im-chat-window__header-name'))
                editors = page.locator('.xhs-im-input-bar-editor')
                chat = chat and any(editors.nth(index).is_visible() and editors.nth(index).is_editable()
                                    for index in range(min(editors.count(), 10)))
                captcha = self._visible(page.locator('#captcha-verify-container, .captcha-container'))
                if self_nav or signed_out or chat or captcha:
                    return page
            except Exception:
                continue
        return None

    def check(self):
        keys = ('group_selector', 'chat_header_selector', 'composer_selector', 'sent_message_selector')
        calibrated = bool(self.config.get('calibrated') and all(self.config.get(key) for key in keys)
                          and (self.config.get('bound_targets') or self.config.get('group_identity_selector')))
        result = {'status': 'not_configured', 'calibrated': calibrated}
        if not self.config.get('cdp_url'):
            return result
        stage = 'connect'
        try:
            page = self._open()
            stage = 'page'
            result['status'] = 'check_error'
            if page is None:
                return result
            if self._visible(page.locator('#captcha-verify-container, .captcha-container')):
                result['status'] = 'verification_required'
                return result
            signed_in = self._visible(page.locator('a.bottom-channel[href^="/user/profile/"]').filter(has_text=re.compile(r'^\s*我\s*$')))
            # The IM layout hides the normal navigation. Its active, editable
            # chat UI is alternate evidence; inspect properties, never drafts
            # or conversation text. Hidden leftovers alone are insufficient.
            editors = page.locator('.xhs-im-input-bar-editor')
            chat_ready = (self._visible(page.locator('.xhs-im-chat-window__header-name'))
                          and any(editors.nth(index).is_visible() and editors.nth(index).is_editable()
                                  for index in range(min(editors.count(), 10))))
            signed_in = signed_in or chat_ready
            signed_out = self._visible(page.locator('.login-container')) or self._visible(page.get_by_role('button', name=re.compile(r'^(登录|立即登录)$')))
            if signed_in != signed_out:
                result['status'] = 'logged_in' if signed_in else 'logged_out'
        except Exception:
            # No raw browser exception or page contents leave the machine.
            result['status'] = 'browser_closed' if stage == 'connect' else 'check_error'
        finally:
            try:
                self._close()
            except Exception:
                result['status'] = 'check_error'
        return result

    def open_login(self):
        from .xiaohongshu_browser import ensure_browser
        endpoint = urlsplit(normalize_base_url(self.config['cdp_url']))
        if endpoint.scheme != 'http':
            raise ValueError('专用 Chrome 登录需要本机 HTTP 调试端口')
        ensure_browser(Path(self.config['profile_dir']), endpoint.port or 18781)
        try:
            page = self._open()
            if page is None:
                raise ValueError('专用浏览器的小红书页面未就绪')
            page.bring_to_front()
        finally:
            self._close()
