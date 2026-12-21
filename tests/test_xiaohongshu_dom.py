"""Opt-in real DOM checks on local, fictional conversations only."""
import os
import unittest
from unittest.mock import patch

from film_share.sender_agent import DriverNotConfigured, XiaohongshuBrowserDriver


@unittest.skipUnless(os.getenv('BINDING_TEST_BROWSER') == '1', 'opt-in local browser DOM checks')
class XiaohongshuDOMTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        self.runtime = sync_playwright().start()
        self.addCleanup(self.runtime.stop)
        self.browser = self.runtime.chromium.launch(channel='chrome', headless=True)
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page()
        self.config = {
            'calibrated': True, 'cdp_url': 'http://127.0.0.1:9222',
            'group_selector': '#group', 'chat_header_selector': '#header',
            'group_identity_selector': '#identity', 'composer_selector': '#composer',
            'sent_message_selector': '.outgoing',
        }
        self.job = {'target_name': 'Fictional test group', 'target_identifier': 'fictional-group-1',
                    'text': 'first line\nsecond line'}

    def conversation(self, editor):
        self.page.set_content('''<button id="group">Fictional test group</button>
            <h1 id="header">Fictional test group</h1><span id="identity">fictional-group-1</span>
            <div class="outgoing">earlier fictional message</div>''' + editor + '''
            <script>
            window.clicks = 0;
            document.querySelector('#group').onclick = () => window.clicks++;
            document.querySelector('#composer').onkeydown = (event) => {
              if (event.key !== 'Enter' || event.shiftKey) return;
              event.preventDefault();
              const editor = event.currentTarget;
              const message = document.createElement('div');
              message.className = 'outgoing';
              message.style.whiteSpace = 'pre-wrap';
              message.textContent = editor.isContentEditable ? editor.innerText : editor.value;
              document.body.appendChild(message);
              if (editor.isContentEditable) editor.innerText = ''; else editor.value = '';
            };
            </script>''')

    def test_multiline_send_with_contenteditable_and_textarea(self):
        for editor in ('<div id="composer" contenteditable="true"></div>',
                       '<textarea id="composer"></textarea>'):
            with self.subTest(editor=editor):
                self.conversation(editor)
                driver = XiaohongshuBrowserDriver(self.config)
                with patch.object(driver, '_open', return_value=self.page):
                    driver.send(self.job)
                self.assertEqual(self.page.locator('.outgoing').all_inner_texts(),
                                 ['earlier fictional message', 'first line\nsecond line'])

    def test_diagnosis_preserves_contenteditable_draft_and_never_clicks(self):
        self.conversation('<div id="composer" contenteditable="true">private fictional draft</div>')
        driver = XiaohongshuBrowserDriver(self.config)
        with patch.object(driver, '_open', return_value=self.page):
            result = driver.diagnose(self.job)
        self.assertFalse(result['ready'])
        self.assertFalse(result['checks']['draft_empty'])
        self.assertEqual(self.page.locator('#composer').inner_text(), 'private fictional draft')
        self.assertEqual(self.page.evaluate('window.clicks'), 0)
        self.assertEqual(self.page.locator('.outgoing').count(), 1)
        self.assertNotIn('private fictional draft', str(result))

    def test_switches_between_exact_targets_and_stops_on_duplicate_names(self):
        self.conversation('<textarea id="composer"></textarea>')
        self.page.evaluate("""() => {
            const first = document.querySelector('#group');
            const second = first.cloneNode(true);
            second.id = "other";
            second.textContent = "Fictional test group 2";
            first.after(second);
            for (const button of [first, second]) {
                button.className = "group";
                button.onclick = () => document.querySelector('#header').innerText = button.innerText;
            }
            window.deliveries = [];
            document.querySelector('#composer').addEventListener('keydown', event => {
                if (event.key === 'Enter') window.deliveries.push(document.querySelector('#header').innerText);
            });
        }""")
        driver = XiaohongshuBrowserDriver(dict(self.config, group_selector='.group'))
        names = ['Fictional test group 2', self.job['target_name'], 'Fictional test group 2']
        with patch.object(driver, '_open', return_value=self.page):
            for name in names:
                driver.send(dict(self.job, target_name=name))
            self.page.evaluate("document.body.appendChild(document.querySelector('#group').cloneNode(true))")
            with self.assertRaises(DriverNotConfigured):
                driver.send(self.job)
        self.assertEqual(self.page.evaluate('window.deliveries'), names)

    def test_only_sending_can_recover_from_the_dedicated_explore_page(self):
        # Fulfil every request locally. No login or network is involved.
        self.page.route('**/*', lambda route: route.fulfill(content_type='text/html; charset=utf-8', body='''
            <a class="link-wrapper" href="/chat?source=nav">消息</a>
            <script>
              document.querySelector('a').onclick = event => {
                event.preventDefault();
                history.pushState({}, '', '/chat');
                setTimeout(() => {
                  document.body.innerHTML = '<button id="group">Fictional test group</button>' +
                    '<h1 id="header">Fictional test group</h1><textarea id="composer"></textarea>';
                  document.querySelector('#composer').onkeydown = event => {
                    if (event.key !== 'Enter') return;
                    event.preventDefault();
                    const message = document.createElement('pre');
                    message.className = 'outgoing';
                    message.textContent = event.target.value;
                    document.body.appendChild(message);
                    event.target.value = '';
                  };
                }, 50);
              };
            </script>'''))
        start = 'https://www.xiaohongshu.com/explore'
        self.page.goto(start)
        driver = XiaohongshuBrowserDriver(self.config)
        with patch.object(driver, '_open', return_value=self.page):
            self.assertFalse(driver.diagnose(self.job)['ready'])
            self.assertEqual(self.page.url, start)
            self.page.evaluate("document.body.appendChild(document.querySelector('a').cloneNode(true))")
            with self.assertRaises(DriverNotConfigured):
                driver.send(self.job)
            self.assertEqual(self.page.url, start)
            self.page.evaluate("document.querySelectorAll('a')[1].remove()")
            driver.send(self.job)
            self.assertEqual(self.page.locator('.outgoing').all_inner_texts(), [self.job['text']])

    def test_existing_contenteditable_draft_blocks_send(self):
        self.conversation('<div id="composer" contenteditable="true">keep this draft</div>')
        driver = XiaohongshuBrowserDriver(self.config)
        with patch.object(driver, '_open', return_value=self.page):
            with self.assertRaises(DriverNotConfigured):
                driver.send(self.job)
        self.assertEqual(self.page.locator('#composer').inner_text(), 'keep this draft')
        self.assertEqual(self.page.locator('.outgoing').count(), 1)
