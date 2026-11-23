"""Read authentication UI only, never cookies, chat text or input drafts."""
import re
import base64
import json
import os
import socket
import struct
import time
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

    @staticmethod
    def _classify_flags(flags):
        captcha = bool(flags.get('captcha'))
        signed_in = bool(flags.get('signed_in'))
        signed_out = bool(flags.get('signed_out'))
        if captcha:
            return 'verification_required'
        if signed_in != signed_out:
            return 'logged_in' if signed_in else 'logged_out'
        return 'check_error'

    @staticmethod
    def _socket_read(sock, size):
        chunks = []
        while size:
            chunk = sock.recv(size)
            if not chunk:
                raise OSError('CDP 连接已关闭')
            chunks.append(chunk)
            size -= len(chunk)
        return b''.join(chunks)

    @classmethod
    def _cdp_eval(cls, websocket_url, expression):
        """Evaluate one fixed DOM-property expression over a page CDP socket."""
        endpoint = urlsplit(websocket_url)
        if endpoint.scheme != 'ws' or endpoint.hostname not in ('127.0.0.1', 'localhost'):
            raise ValueError('CDP 页面地址不是本机回环地址')
        sock = socket.create_connection((endpoint.hostname, endpoint.port or 80), timeout=4)
        try:
            key = base64.b64encode(os.urandom(16)).decode('ascii')
            path = endpoint.path or '/'
            if endpoint.query:
                path += '?' + endpoint.query
            host = endpoint.hostname if endpoint.port in (None, 80) else f'{endpoint.hostname}:{endpoint.port}'
            request = (f'GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n'
                       f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n').encode()
            sock.sendall(request)
            header = b''
            while b'\r\n\r\n' not in header and len(header) <= 16384:
                chunk = sock.recv(4096)
                if not chunk:
                    raise OSError('CDP 页面连接已关闭')
                header += chunk
            if b' 101 ' not in header.split(b'\r\n', 1)[0]:
                raise OSError('CDP 页面连接握手失败')

            def send(value):
                payload = json.dumps(value, separators=(',', ':')).encode()
                mask = os.urandom(4)
                length = len(payload)
                if length < 126:
                    prefix = bytes((0x81, 0x80 | length))
                elif length < 65536:
                    prefix = bytes((0x81, 0x80 | 126)) + struct.pack('!H', length)
                else:
                    prefix = bytes((0x81, 0x80 | 127)) + struct.pack('!Q', length)
                sock.sendall(prefix + mask + bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload)))

            def receive():
                while True:
                    first, second = cls._socket_read(sock, 2)
                    opcode, masked = first & 0x0F, bool(second & 0x80)
                    length = second & 0x7F
                    if length == 126:
                        length = struct.unpack('!H', cls._socket_read(sock, 2))[0]
                    elif length == 127:
                        length = struct.unpack('!Q', cls._socket_read(sock, 8))[0]
                    mask = cls._socket_read(sock, 4) if masked else b''
                    payload = cls._socket_read(sock, length)
                    if masked:
                        payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
                    if opcode == 0x8:
                        raise OSError('CDP 页面连接已关闭')
                    if opcode == 0x9:
                        # Chrome normally does not ping this short-lived socket;
                        # ignore a ping and wait for the command response.
                        continue
                    if opcode == 0x1:
                        return json.loads(payload.decode('utf-8'))

            send({'id': 1, 'method': 'Runtime.evaluate', 'params': {
                'expression': expression, 'returnByValue': True, 'awaitPromise': False}})
            while True:
                response = receive()
                if response.get('id') == 1:
                    value = response.get('result', {}).get('result', {}).get('value')
                    if not isinstance(value, dict):
                        raise ValueError('CDP 页面检查结果格式不正确')
                    return value
        finally:
            sock.close()

    def _direct_check(self, calibrated):
        """Fallback for Chrome versions whose browser-level CDP hangs."""
        from .xiaohongshu_browser import _debug_pages, _profile_matches
        try:
            endpoint = urlsplit(normalize_base_url(self.config['cdp_url']))
        except (TypeError, ValueError):
            # A malformed local endpoint is a channel configuration problem,
            # not a sender-process failure or proof that login expired.
            return None
        profile = self.config.get('profile_dir')
        if not isinstance(profile, str) or not profile:
            return None
        try:
            if not _profile_matches(profile, endpoint.port or 18781):
                return None
            raw_pages = _debug_pages(endpoint.port or 18781)
        except (ConnectionError, OSError, ValueError):
            # A closed dedicated browser is a recoverable channel state. It
            # must not terminate the sender or be reported as an expired login.
            return None
        pages = [page for page in raw_pages
                 if isinstance(page, dict) and page.get('type') == 'page'
                 and urlsplit(page.get('url', '')).scheme == 'https'
                 and urlsplit(page.get('url', '')).hostname == 'www.xiaohongshu.com'
                 and page.get('webSocketDebuggerUrl')]
        if not pages:
            return None
        configured = next((page for page in pages if page.get('url') == self.config.get('page_url')), None)
        ordered = [configured] + [page for page in pages if page is not configured] if configured else pages
        expression = '''(() => {
          const visible = el => { if (!el) return false; const s = getComputedStyle(el), r = el.getBoundingClientRect();
            return s.display !== 'none' && s.visibility !== 'hidden' && Number(s.opacity || 1) > 0 && r.width > 0 && r.height > 0; };
          const selfNav = [...document.querySelectorAll('a.bottom-channel[href^="/user/profile/"]')]
            .some(el => visible(el) && el.textContent.trim() === '我');
          const signedOut = [...document.querySelectorAll('.login-container')].some(visible) ||
            [...document.querySelectorAll('button')].some(el => visible(el) && /^(登录|立即登录)$/.test(el.textContent.trim()));
          const captcha = [...document.querySelectorAll('#captcha-verify-container, .captcha-container')].some(visible);
          const header = [...document.querySelectorAll('.xhs-im-chat-window__header-name')].some(visible);
          const editor = [...document.querySelectorAll('.xhs-im-input-bar-editor')].some(el =>
            visible(el) && (el.isContentEditable || el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && !el.disabled);
          return {signed_in: selfNav || (header && editor), signed_out: signedOut, captcha};
        })()'''
        for page in ordered:
            try:
                for attempt in range(3):
                    flags = self._cdp_eval(page['webSocketDebuggerUrl'], expression)
                    status = self._classify_flags(flags)
                    if status != 'check_error' or flags.get('captcha'):
                        return {'status': status, 'calibrated': calibrated}
                    # The IM shell can mount its header/editor shortly after
                    # the page target appears in /json/list.
                    if attempt < 2:
                        time.sleep(0.5)
            except Exception:
                continue
        return {'status': 'check_error', 'calibrated': calibrated}

    def check(self):
        keys = ('group_selector', 'chat_header_selector', 'composer_selector', 'sent_message_selector')
        # 小红书群没有稳定、可由用户填写的群标识。发送端通过群列表中的
        # 唯一名称和会话标题进行双重确认，旧版 bound_targets 和
        # group_identity_selector 配置继续保留以便兼容，但不再是必填项。
        calibrated = bool(self.config.get('calibrated') and all(self.config.get(key) for key in keys))
        result = {'status': 'not_configured', 'calibrated': calibrated}
        if not self.config.get('cdp_url'):
            return result
        # Chrome 157 may expose the page-level CDP targets while its
        # browser-level Playwright websocket never completes. Use the fixed
        # page-level read-only probe first for the real dedicated profile;
        # the Playwright path remains available for controlled/test pages.
        if self.config.get('profile_dir'):
            direct = self._direct_check(calibrated)
            if direct is not None and direct.get('status') != 'check_error':
                return direct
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
            if stage == 'connect':
                fallback = self._direct_check(calibrated)
                result = fallback or {'status': 'browser_closed', 'calibrated': calibrated}
            else:
                result['status'] = 'check_error'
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
