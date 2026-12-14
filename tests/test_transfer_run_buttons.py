"""Exercise the built transfer page with an intercepted engine and fictional tasks."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit


@unittest.skipUnless(os.getenv('BINDING_TEST_BROWSER') == '1', 'opt-in local browser DOM checks')
class TransferRunButtonsTests(unittest.TestCase):
    def test_buttons_open_output_and_submit_the_selected_tasks_once(self):
        from playwright.sync_api import expect, sync_playwright

        static = Path(__file__).resolve().parents[1] / 'film_share' / 'static'
        tasks = [{'task_uid': key, 'taskname': title, 'savepath': '/示例',
                  'shareurl': 'https://example.invalid/' + key}
                 for key, title in [('a', '示例甲'), ('b', '示例乙')]]
        tasks[0].update(shareurl_ban='旧引擎暂停提示', _binding_task_key='a' * 64)
        probe_status = 'available'
        reads = {
            '/api/transfer-task-titles': {'titles': {}},
            '/api/source-links/status': {'items': [{'status': 'available'}]},
            '/api/session': {'authenticated': True, 'csrf': 'fixture'},
            '/api/state': {'settings': {}, 'engine': {'bundled': True}, 'sender_agent': {'paired': True, 'online': False}},
            '/api/update-notifications': {'works': [], 'subscriptions': [], 'batches': [], 'sender_online': False},
            '/api/operations': {'scheduler': {'status': 'stale', 'running': False, 'next_run_at': '2026-11-29T12:00:00Z'}},
            '/api/engine-runs': {'items': []},
            '/api/engine/api/sync/tasks': {'data': {'sync_tasks': []}},
            '/api/engine/api/binding/admin/config': {
                'data': {'config': {'tasklist': tasks, 'accounts': []}, 'revision': 'test-revision'}},
        }
        requests = []
        errors = []
        checks = []
        writes = []
        calls = []
        held_projections = []
        reviews = []
        hold_next_projection = False

        def intercept(route):
            nonlocal hold_next_projection
            path = urlsplit(route.request.url).path
            calls.append(path)
            if path == '/api/transfer-task-titles' and hold_next_projection:
                hold_next_projection = False
                held_projections.append(route)
            elif route.request.method == 'POST' and path == '/api/engine/api/binding/admin/run':
                requests.append(route.request.post_data_json)
                route.fulfill(content_type='text/event-stream', body='data: fixture-output\n\ndata: [DONE]\n\n')
            elif path == '/api/source-links/check':
                checks.append(route.request.post_data_json)
                route.fulfill(json={'status': probe_status})
            elif path == '/api/transfer-reviews/resolve':
                review = route.request.post_data_json
                reviews.append(review)
                route.fulfill(json={'status': 'released' if review['confirmed_absent'] else 'pending'})
            elif path == '/api/engine/api/binding/admin/config' and route.request.method == 'POST':
                writes.append(route.request.post_data_json)
                route.abort()
            elif path in reads:
                route.fulfill(json=reads[path])
            elif path == '/':
                route.fulfill(path=static / 'index.html', content_type='text/html')
            elif path.startswith('/assets/'):
                route.fulfill(path=static / 'assets' / Path(path).name)
            else:
                route.abort()

        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(channel='chrome', headless=True)
            try:
                page = browser.new_page()
                page.route('**/*', intercept)
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto('https://binding.invalid/#transfer/tasks')
                paused_row = page.get_by_role('row').filter(has_text='示例甲')
                expect(paused_row).not_to_contain_text('上次暂停原因')
                expect(paused_row).not_to_contain_text('旧引擎暂停提示')

                def close_open_task_menus():
                    page.locator('details.task-actions-menu[open]').evaluate_all(
                        "nodes => nodes.forEach(node => node.removeAttribute('open'))"
                    )

                def task_run_button(row):
                    close_open_task_menus()
                    menu = row.locator('details.task-actions-menu')
                    if not menu.get_by_role('button', name='运行', exact=True).is_visible():
                        menu.locator('summary').click()
                    return menu.get_by_role('button', name='运行', exact=True)

                def click_bulk_run():
                    page.get_by_role('button', name='运行全部任务').click()
                    confirm = page.get_by_role('dialog', name='确认运行全部任务')
                    confirm.get_by_role('button', name='确认运行', exact=True).click()

                for trigger, title, expected in [
                    (lambda: task_run_button(paused_row), '示例甲', [tasks[0]]),
                    (lambda: task_run_button(page.get_by_role('row').filter(has_text='示例乙')), '示例乙', [tasks[1]]),
                    (click_bulk_run, '全部已保存任务', tasks),
                ]:
                    with self.subTest(button=trigger):
                        before = len(requests)
                        if title == '全部已保存任务':
                            trigger()
                        else:
                            trigger().click()
                        dialog = page.get_by_role('dialog', name='运行结果 · ' + title)
                        expect(dialog.get_by_label('任务运行输出')).to_contain_text('fixture-output')
                        expect(dialog.get_by_text('输出已接收，结果待核对', exact=True)).to_be_visible()
                        payload = {'tasklist': expected, 'revision': 'test-revision'}
                        if tasks[0] in expected:
                            payload['retry_paused'] = True
                        self.assertEqual(requests[before:], [payload])
                        dialog.get_by_role('button', name='关闭', exact=True).click()
                        expect(dialog).to_have_count(0)
                probe_status = 'empty'
                before = len(requests)
                task_run_button(paused_row).click()
                dialog = page.get_by_role('dialog', name='运行结果 · 示例甲')
                expect(dialog.get_by_text('本次未启动转存', exact=True)).to_be_visible()
                expect(dialog.get_by_label('任务运行输出')).to_contain_text('目录为空')
                self.assertEqual(len(requests), before)
                self.assertEqual(checks, [{'task_key': 'a' * 64}] * 3)
                self.assertEqual(writes, [])
                self.assertEqual(errors, [])
                dialog.get_by_role('button', name='关闭', exact=True).click()
                expect(dialog).to_have_count(0)

                # A Sunday in Beijing. Only an eligible, still-confirmed peer may launch the group.
                page.clock.set_fixed_time('2026-11-29T14:00:00Z')
                probe_status = 'invalid'
                def candidate(number, **timing):
                    return {'task_uid': str(number), '_binding_task_key': f'{number:064x}',
                            'taskname': f'测试来源{number}', 'savepath': '/示例',
                            'shareurl': f'https://example.invalid/{number}', **timing}
                paused = candidate(1, runweek=[])
                expired = candidate(2, enddate='2026-11-28')
                wrong_weekday = candidate(3, runweek=[1])
                banned = candidate(4, shareurl_ban='失效')
                usable = candidate(5, runweek=[7])
                later = candidate(6)
                keys = [row['_binding_task_key'] for row in [tasks[0], paused, expired, wrong_weekday, banned, usable, later]]
                groups = {key: {'priority': i, 'task_keys': keys} for i, key in enumerate(keys, 1)}
                tasks.extend([paused, expired, wrong_weekday, banned, usable, later])
                projection = reads['/api/transfer-task-titles']
                projection['source_groups'] = groups
                page.reload()
                expect(paused_row.get_by_text('主来源', exact=True)).to_be_visible()
                expect(page.get_by_role('row').filter(has_text='测试来源5').get_by_text('备用来源 5', exact=True)).to_be_visible()
                before = len(requests)
                calls.clear()
                task_run_button(paused_row).click()
                expect(dialog.get_by_label('任务运行输出')).to_contain_text('已改用《测试来源5》的备用来源 5')
                expect(dialog.get_by_label('任务运行输出')).to_contain_text('fixture-output')
                self.assertEqual(requests[before:], [{'tasklist': [usable], 'revision': 'test-revision'}])
                check_at = calls.index('/api/source-links/check')
                fresh_at = calls.index('/api/transfer-task-titles', check_at + 1)
                self.assertGreater(calls.index('/api/engine/api/binding/admin/run'), fresh_at)
                dialog.get_by_role('button', name='关闭', exact=True).click()
                expect(dialog).to_have_count(0)

                # Keep the displayed primary, revoke its group before the click.
                expect(paused_row.get_by_text('主来源', exact=True)).to_be_visible()
                projection['source_groups'] = {}
                before = len(requests)
                task_run_button(paused_row).click()
                expect(dialog.get_by_text('本次未启动转存', exact=True)).to_be_visible()
                self.assertEqual(len(requests), before)
                dialog.get_by_role('button', name='关闭', exact=True).click()
                expect(dialog).to_have_count(0)

                # A changed exact key is never a substitute trigger, even if the projection includes peers.
                projection['source_groups'] = groups
                probe_status = 'changed'
                task_run_button(paused_row).click()
                expect(dialog.get_by_text('本次未启动转存', exact=True)).to_be_visible()
                self.assertEqual(len(requests), before)
                dialog.get_by_role('button', name='关闭', exact=True).click()
                expect(dialog).to_have_count(0)

                tasks[:] = [tasks[0], tasks[1], usable]
                keys = [tasks[0]['_binding_task_key'], usable['_binding_task_key']]
                projection['source_groups'] = {key: {'priority': i, 'task_keys': keys} for i, key in enumerate(keys, 1)}
                probe_status = 'invalid'
                hold_next_projection = True
                page.reload()
                # Even while the initial title/group request is pending, a single click resolves current peers.
                task_run_button(paused_row).click()
                expect(dialog.get_by_label('任务运行输出')).to_contain_text('fixture-output')
                self.assertEqual(requests[before:], [{'tasklist': [usable], 'revision': 'test-revision'}])
                self.assertEqual(len(held_projections), 1)
                held_projections[0].fulfill(json={'titles': {}, 'source_groups': {}})
                dialog.get_by_role('button', name='关闭', exact=True).click()
                expect(dialog).to_have_count(0)
                # Bulk already contains the eligible sibling and the independently selected task.
                before = len(requests)
                click_bulk_run()
                expect(page.get_by_role('dialog', name='运行结果 · 全部已保存任务').get_by_label('任务运行输出')).to_contain_text('fixture-output')
                self.assertEqual(requests[before:], [{'tasklist': [tasks[1], usable], 'revision': 'test-revision'}])
                self.assertEqual(writes, [])
                self.assertEqual(errors, [])
                page.get_by_role('dialog').get_by_role('button', name='关闭', exact=True).click()
                expect(dialog).to_have_count(0)
                before = len(requests)
                attempt = 'c' * 32
                key = 'a' * 64
                projection['pending_transfers'] = [{'attempt_id': attempt, 'task_key': key,
                    'title': '示例甲', 'drive': 'baidu', 'path': '/示例', 'season': 1, 'unit': '集',
                    'number': 26, 'parts': ''}]
                page.reload()
                expect(paused_row.get_by_text('主来源', exact=True)).to_be_visible()
                expect(page.get_by_role('heading', name='待核对的转存')).to_have_count(0)
                expect(page.get_by_role('button', name='重新核对目录')).to_have_count(0)
                search = page.get_by_placeholder('任务名或分享地址')
                search.fill('示例乙')
                expect(page.get_by_role('table').get_by_role('row')).to_have_count(2)
                expect(page.get_by_role('row').filter(has_text='示例乙')).to_be_visible()
                self.assertEqual(reviews, [])
                self.assertEqual(len(requests), before)
                page.goto('https://binding.invalid/#updates/settings')
                expect(page.get_by_text('群消息执行端已离线', exact=False)).to_be_visible()
                reads['/api/update-notifications']['sender_online'] = True
                page.reload()
                expect(page.get_by_text('还没有已登记作品', exact=True)).to_be_visible()
                expect(page.get_by_text('群消息执行端已离线', exact=False)).to_have_count(0)
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def test_page_open_surfaces_failed_run_and_rechecks_uncached_source(self):
        from playwright.sync_api import expect, sync_playwright

        static = Path(__file__).resolve().parents[1] / 'film_share' / 'static'
        key = 'a' * 64
        task = {'task_uid': 'failed-task', 'taskname': '失败示例', 'savepath': '/示例',
                'shareurl': 'https://pan.quark.cn/s/failed', '_binding_task_key': key}
        reads = {
            '/api/transfer-task-titles': {'titles': {}},
            '/api/source-links/status': {'items': [{'status': 'unchecked'}]},
            '/api/session': {'authenticated': True, 'csrf': 'fixture'},
            '/api/state': {'settings': {}, 'engine': {'bundled': True},
                           'sender_agent': {'paired': False, 'online': False},
                           'transfer_runs': [{
                               'id': 7, 'status': 'failed', 'error_message': '来源链接已失效',
                               'source_url': task['shareurl'], 'save_path': task['savepath'],
                               'account': '', 'ended_at': '2026-12-14T00:00:01Z'}]},
            '/api/update-notifications': {'works': [], 'subscriptions': [], 'batches': [], 'sender_online': False},
            '/api/operations': {'scheduler': {'status': 'idle', 'running': False}},
            '/api/engine-runs': {'items': []},
            '/api/engine/api/sync/tasks': {'data': {'sync_tasks': []}},
            '/api/engine/api/binding/admin/config': {
                'data': {'config': {'tasklist': [task], 'accounts': []}, 'revision': 'test-revision'}},
        }
        checks = []

        def intercept(route):
            path = urlsplit(route.request.url).path
            if path == '/api/source-links/check':
                checks.append(route.request.post_data_json)
                route.fulfill(json={'status': 'invalid', 'checked_at': '2026-12-14T00:00:02Z'})
            elif path in reads:
                route.fulfill(json=reads[path])
            elif path == '/':
                route.fulfill(path=static / 'index.html', content_type='text/html')
            elif path.startswith('/assets/'):
                route.fulfill(path=static / 'assets' / Path(path).name)
            else:
                route.abort()

        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(channel='chrome', headless=True)
            try:
                page = browser.new_page()
                page.route('**/*', intercept)
                page.goto('https://binding.invalid/#transfer/tasks')
                row = page.get_by_role('row').filter(has_text='失败示例')
                expect(row.get_by_text('执行失败', exact=True)).to_be_visible()
                expect(row).to_contain_text('来源链接已失效')
                expect(row).to_contain_text('已失效')
                self.assertEqual(checks, [{'task_key': key}])
            finally:
                browser.close()
