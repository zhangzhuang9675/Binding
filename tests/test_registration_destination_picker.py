import os
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


STATIC = Path(__file__).resolve().parents[1] / 'film_share' / 'static'


@unittest.skipUnless(os.environ.get('BINDING_TEST_BROWSER') == '1', 'opt-in local browser DOM checks')
class DestinationPickerTests(unittest.TestCase):
    def test_catalog_destinations_follow_the_title_and_reach_save(self):
        from playwright.sync_api import expect, sync_playwright

        saved, errors = [], []
        def intercept(route):
            url = urlsplit(route.request.url)
            if url.path == '/':
                return route.fulfill(path=STATIC / 'index.html')
            if url.path.startswith('/assets/'):
                return route.fulfill(path=STATIC / 'assets' / Path(url.path).name)
            if url.path == '/api/resources/prefill':
                title = parse_qs(url.query)['title'][0]
                locations = [('quark', 'Q', '/夸克/' + title), ('baidu', 'B', '/百度/' + title),
                             ('quark', '其他账号', '/其他位置')]
                if title == '同名':
                    locations.append(('baidu', 'B', '/同名其他季'))
                return route.fulfill(json={'title': title, 'records': [], 'folders': [
                    {'drive': d, 'account': a, 'path': p, 'name': title, 'folder_id': p}
                    for d, a, p in locations]})
            if url.path == '/api/resources' and route.request.method == 'POST':
                saved.append(route.request.post_data_json)
                return route.fulfill(json={'id': 1})
            responses = {
                '/api/session': {'authenticated': True, 'csrf': 'fixture'},
                '/api/state': {'settings': {'baidu_account': 'B', 'quark_account': 'Q'}, 'engine': {'bundled': True}},
                '/api/resources/titles': {'items': [{'title': t, 'folder_count': 2} for t in ('同名', '正式片名')]},
                '/api/resources': {'items': [], 'total': 0, 'page': 1},
            }
            route.fulfill(json=responses.get(url.path, {}))

        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(channel='chrome', headless=True)
            try:
                page = browser.new_page()
                page.set_default_timeout(5500)
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.route('**/*', intercept)
                page.goto('https://binding.invalid/#resources/register')
                page.get_by_role('button', name='新增登记', exact=True).first.click()
                def select(title):
                    page.get_by_role('combobox', name='正式作品名称').click()
                    page.get_by_role('option', name=title, exact=True).click()
                    page.get_by_role('button', name='下一步：更新信息').click()
                    page.locator('.resource-registration-form textarea').fill('更新中')
                    page.get_by_role('button', name='下一步：转存来源').click()
                paths = page.locator('.resource-destination-grid input')
                select('同名')
                expect(paths.nth(0)).to_have_value('')
                expect(paths.nth(1)).to_have_value('/夸克/同名')
                page.get_by_role('button', name='1 作品信息').click()
                select('正式片名')
                expect(paths.nth(0)).to_have_value('/百度/正式片名')
                expect(paths.nth(1)).to_have_value('/夸克/正式片名')
                paths.nth(0).fill('/百度/手动选择')
                page.get_by_role('button', name='添加夸克来源').click()
                page.get_by_role('textbox', name='转存来源链接', exact=False).last.fill('https://pan.quark.cn/s/test')
                page.get_by_role('button', name='保存作品与链接').click()
                expect(page.get_by_role('button', name='新增登记', exact=True).first).to_be_visible()
                self.assertEqual([(r['baidu_save_path'], r['quark_save_path']) for r in saved],
                                 [('/百度/手动选择', '/夸克/正式片名')])
                self.assertEqual(errors, [])
            finally:
                browser.close()
