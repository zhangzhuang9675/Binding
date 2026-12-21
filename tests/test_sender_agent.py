import json
import os
import tempfile
import types
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from film_share.sender_agent import main, run, XiaohongshuBrowserDriver, DriverNotConfigured, pair_local, _AgentHealth, _atomic_json
from film_share.sender_transport import SenderTransportError, SenderLeaseLost, SenderOutcomeConflict, OutcomeOutbox


def _job(job_id=1, text="影视更新"):
    return {
        "id": job_id,
        "target_channel": "qq",
        "target_name": "123",
        "target_identifier": "123",
        "text": text,
    }


class FakeClient:
    def __init__(self, jobs=(), finish_error=None):
        self.base_url = "http://127.0.0.1:18679"
        self.jobs = list(jobs)
        self.finish_error = finish_error
        self.next_calls = []
        self.finished = []

    def next_job(self, job_id=None):
        self.next_calls.append(job_id)
        if not self.jobs:
            return None
        job = self.jobs.pop(0)
        if job_id is not None and job["id"] != job_id:
            return None
        return job

    def finish(self, result):
        self.finished.append(dict(result))
        if self.finish_error:
            error, self.finish_error = self.finish_error, None
            raise error
        return {"id": result["id"], "status": result["status"], "last_error": result["error"]}

    def recover(self):
        return []

    def heartbeat(self, state, job_id=None):
        return {'ok': True}

    def xhs_command(self):
        return None

    def xhs_report(self, _report):
        return {'ok': True}


class FakeQQ:
    sends = []
    exception = None

    def __init__(self, *_args, **_kwargs):
        pass

    def send(self, job):
        type(self).sends.append(job["id"])
        if type(self).exception:
            raise type(self).exception


class ChatPage:
    """Small browser boundary double; no browser or network is started."""
    def __init__(self, name='影视群', identity='group-22'):
        self.url='https://www.xiaohongshu.com/explore'
        self.name=self.header=name
        self.identity=identity
        self.draft=''
        self.messages=[]
        self.composer_accesses=0
        self.presses=[]
        self.clicks=[]
        self.on_fill=None

    def locator(self, selector):
        if selector == 'composer':
            self.composer_accesses += 1
        if selector not in ('groups','header','identity','composer','messages'):
            raise AssertionError(f'unexpected selector {selector}')
        return ChatLocator(self,selector)

    def wait_for_timeout(self,_milliseconds):
        pass


class ChatLocator:
    def __init__(self,page,kind,index=0):
        self.page,self.kind,self.index=page,kind,index

    @property
    def first(self): return self

    def count(self):
        return len(self.page.messages) if self.kind=='messages' else 1

    def nth(self,index):
        return ChatLocator(self.page,self.kind,index)

    def inner_text(self,**_kwargs):
        return {'groups':lambda:self.page.name,'header':lambda:self.page.header,
                'identity':lambda:self.page.identity,'composer':lambda:self.page.draft,
                'messages':lambda:self.page.messages[self.index]}[self.kind]()

    def click(self,**_kwargs): self.page.clicks.append(self.kind)
    def evaluate(self,_script):
        return {'tag': 'TEXTAREA', 'editable': True}
    def is_visible(self): return True
    def is_editable(self): return True
    def input_value(self): return self.page.draft
    def fill(self,text):
        self.page.draft=text
        if self.page.on_fill:
            self.page.on_fill()
    def press(self,key):
        self.page.presses.append(key)
        self.page.messages.append(self.page.draft)
        self.page.draft=''


def xhs_config(**overrides):
    return {'calibrated':True,'group_selector':'groups','chat_header_selector':'header',
            'composer_selector':'composer','sent_message_selector':'messages',**overrides}


def xhs_job(identifier='group-22'):
    return {**_job(),'target_channel':'xiaohongshu','target_name':'影视群','target_identifier':identifier}


class MultiGroupPage(ChatPage):
    """Browser double that changes the visible header after group selection."""
    def __init__(self):
        super().__init__(name='第一群')
        self.groups = ['第一群', '第二群']

    def locator(self, selector):
        if selector == 'groups':
            return MultiGroupLocator(self)
        return super().locator(selector)


class MultiGroupLocator(ChatLocator):
    def __init__(self, page, index=None):
        super().__init__(page, 'groups', index or 0)

    def count(self):
        return len(self.page.groups)

    def nth(self, index):
        return MultiGroupLocator(self.page, index)

    def inner_text(self, **_kwargs):
        return self.page.groups[self.index]

    def click(self, **_kwargs):
        self.page.header = self.page.groups[self.index]
        self.page.clicks.append(self.page.groups[self.index])


class SenderAgentRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.lock_patch = patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name})
        self.lock_patch.start()
        root = Path(self.temp.name)
        self.config_path = root / "sender.json"
        self.config_path.write_text(json.dumps({
            "base_url": "http://127.0.0.1:18679",
            "token": "test-token",
            "outbox_path": str(root / "outcomes.sqlite3"),
            "poll_seconds": 1,
        }), encoding="utf-8")
        FakeQQ.sends = []
        FakeQQ.exception = None

    def tearDown(self):
        self.lock_patch.stop()
        self.temp.cleanup()

    def test_xiaohongshu_diagnostic_cli_never_enters_queue_runner(self):
        output=Path(self.temp.name)/'diagnostic.json'
        with patch('film_share.sender_agent.run',side_effect=AssertionError('queue accessed')):
            code=main(['--config',str(self.config_path),'--diagnose-xiaohongshu',
                       '--target-name','test','--target-identifier','fictional-test-id',
                       '--diagnostic-file',str(output)])
        self.assertEqual(code,2)
        result=json.loads(output.read_text(encoding='utf-8'))
        self.assertFalse(result['ready'])
        self.assertFalse(result['calibrated'])
        self.assertIn('CDP',result['issues'][0])
        self.assertNotIn('test-token',output.read_text(encoding='utf-8'))

    def test_xiaohongshu_diagnosis_cannot_be_combined_with_sending(self):
        with patch('film_share.sender_agent.run',side_effect=AssertionError('queue accessed')):
            with self.assertRaises(SystemExit) as error:
                main(['--diagnose-xiaohongshu','--target-name','test',
                      '--target-identifier','fictional-test-id','--job-id','23'])
        self.assertEqual(error.exception.code,2)

    def test_xiaohongshu_diagnostic_refuses_to_overwrite_config(self):
        original=self.config_path.read_bytes()
        with patch.object(XiaohongshuBrowserDriver,'diagnose',side_effect=AssertionError('browser accessed')):
            with self.assertRaisesRegex(ValueError,'配置'):
                main(['--config',str(self.config_path),'--diagnose-xiaohongshu',
                      '--target-name','test','--target-identifier','test-id',
                      '--diagnostic-file',str(self.config_path)])
        self.assertEqual(self.config_path.read_bytes(),original)

    def test_once_claims_and_sends_exactly_one_job(self):
        first = FakeClient([_job(1), _job(2)])
        with patch("film_share.sender_agent.SenderClient", return_value=first), \
             patch("film_share.qq_desktop.QQDesktopSender", FakeQQ):
            self.assertEqual(run(self.config_path, once=True), 0)
        self.assertEqual(first.next_calls, [None])
        self.assertEqual(FakeQQ.sends, [1])
        self.assertEqual([result["id"] for result in first.finished], [1])

    def test_xiaohongshu_check_failure_does_not_block_qq_delivery(self):
        client = FakeClient([_job(17)])
        with patch("film_share.sender_agent.SenderClient", return_value=client), \
             patch("film_share.qq_desktop.QQDesktopSender", FakeQQ), \
             patch("film_share.sender_channels.XiaohongshuMonitor.tick", side_effect=SenderTransportError("xhs check unavailable")):
            self.assertEqual(run(self.config_path, once=True), 0)
        self.assertEqual(FakeQQ.sends, [17])
        self.assertEqual([result["id"] for result in client.finished], [17])

    def test_targeted_job_id_is_passed_to_exact_claim(self):
        client = FakeClient([_job(23)])
        with patch("film_share.sender_agent.SenderClient", return_value=client), \
             patch("film_share.qq_desktop.QQDesktopSender", FakeQQ):
            self.assertEqual(run(self.config_path, job_id=23), 0)
        self.assertEqual(client.next_calls, [23])
        self.assertEqual(FakeQQ.sends, [23])

    def test_targeted_missing_job_returns_failure_instead_of_success(self):
        client = FakeClient([])
        with patch("film_share.sender_agent.SenderClient", return_value=client):
            self.assertEqual(run(self.config_path, job_id=404), 2)
        self.assertEqual(client.next_calls, [404])

    def test_status_path_cannot_replace_config_or_outbox(self):
        original = self.config_path.read_bytes()
        config = json.loads(original)
        config['status_path'] = str(self.config_path)
        self.config_path.write_text(json.dumps(config), encoding='utf-8')
        with patch('film_share.sender_agent.SenderClient', return_value=FakeClient([])):
            self.assertEqual(run(self.config_path, once=True), 2)
        self.assertEqual(self.config_path.read_text(encoding='utf-8'), json.dumps(config))

    def test_failed_report_retries_saved_result_without_resending(self):
        first = FakeClient([_job(5)], SenderTransportError("temporarily offline"))
        second = FakeClient([])
        with patch("film_share.sender_agent.SenderClient", side_effect=[first, second]), \
             patch("film_share.qq_desktop.QQDesktopSender", FakeQQ):
            self.assertEqual(run(self.config_path, once=True), 2)
            self.assertEqual(run(self.config_path, once=True), 0)
        self.assertEqual(FakeQQ.sends, [5])
        self.assertEqual(second.finished, [{"id": 5, "status": "sent", "error": ""}])

    def test_manually_resolved_outbox_conflict_does_not_block_next_job(self):
        first = FakeClient([_job(51)], SenderOutcomeConflict("manually reconciled"))
        second = FakeClient([_job(52)])
        with patch('film_share.sender_agent.SenderClient', side_effect=[first, second]), \
             patch('film_share.qq_desktop.QQDesktopSender', FakeQQ):
            self.assertEqual(run(self.config_path, once=True), 0)
            self.assertEqual(run(self.config_path, once=True), 0)
        self.assertEqual(FakeQQ.sends, [51, 52])
        self.assertEqual(OutcomeOutbox(self.config_path.with_name('outcomes.sqlite3')).pending(), [])
        self.assertEqual([row['id'] for row in OutcomeOutbox(self.config_path.with_name('outcomes.sqlite3')).quarantined()], [51])

    def test_interrupted_driver_is_reported_unknown_without_reexecution(self):
        first = FakeClient([_job(9)])
        second = FakeClient([])
        FakeQQ.exception = KeyboardInterrupt("stop")
        with patch("film_share.sender_agent.SenderClient", side_effect=[first, second]), \
             patch("film_share.qq_desktop.QQDesktopSender", FakeQQ):
            with self.assertRaises(KeyboardInterrupt):
                run(self.config_path, once=True)
            FakeQQ.exception = None
            self.assertEqual(run(self.config_path, once=True), 0)
        self.assertEqual(FakeQQ.sends, [9])
        self.assertEqual(second.finished[0]["status"], "unknown")

    def test_targeted_failed_report_is_only_acknowledged_on_restart(self):
        first=FakeClient([_job(15)],SenderTransportError('offline'))
        second=FakeClient([_job(15)])
        FakeQQ.exception=RuntimeError('not sent')
        with patch('film_share.sender_agent.SenderClient',side_effect=[first,second]), patch('film_share.qq_desktop.QQDesktopSender',FakeQQ):
            self.assertEqual(run(self.config_path,job_id=15),2)
            FakeQQ.exception=None
            self.assertEqual(run(self.config_path,job_id=15),2)
        self.assertEqual(FakeQQ.sends,[15])
        self.assertEqual(second.next_calls,[])

    def test_main_forwards_targeted_job_id(self):
        with patch("film_share.sender_agent.run", return_value=0) as mocked:
            self.assertEqual(main(["--config", str(self.config_path), "--once", "--job-id", "23"]), 0)
        mocked.assert_called_once_with(self.config_path, once=True, job_id=23)

    def test_status_file_records_success_without_message_or_token(self):
        client=FakeClient([_job(42,'private-message')])
        with patch('film_share.sender_agent.SenderClient',return_value=client), patch('film_share.qq_desktop.QQDesktopSender',FakeQQ):
            self.assertEqual(run(self.config_path,once=True),0)
        status=json.loads(self.config_path.with_name('sender-status.json').read_text(encoding='utf-8'))
        self.assertEqual(status['state'],'stopped')
        self.assertEqual(status['last_job_id'],42)
        self.assertEqual(status['last_result'],'sent')
        self.assertIn('updated_at',status)
        self.assertNotIn('private-message',json.dumps(status))
        self.assertNotIn('test-token',json.dumps(status))

    def test_broken_outbox_reports_failure_without_desktop_send(self):
        self.config_path.with_name('outcomes.sqlite3').write_text('not sqlite',encoding='utf-8')
        with patch('film_share.sender_agent.SenderClient',return_value=FakeClient([_job(8)])), patch('film_share.qq_desktop.QQDesktopSender',FakeQQ):
            self.assertEqual(run(self.config_path,once=True),2)
        self.assertEqual(FakeQQ.sends,[])

    def test_continuous_agent_waits_for_server_start_before_claiming(self):
        client=FakeClient([_job(8)])
        attempts=[]
        def heartbeat(state,job_id=None):
            attempts.append(state)
            if len(attempts)==1:
                raise SenderTransportError('server not started')
            return {'ok':True}
        client.heartbeat=heartbeat
        FakeQQ.exception=KeyboardInterrupt('end test after driver')
        with patch('film_share.sender_agent.SenderClient',return_value=client), patch('film_share.qq_desktop.QQDesktopSender',FakeQQ), patch('film_share.sender_agent.time.sleep'):
            with self.assertRaises(KeyboardInterrupt):
                run(self.config_path)
        self.assertEqual(FakeQQ.sends,[8])
        self.assertEqual(client.next_calls,[None])

    def test_rejected_lease_at_send_boundary_stops_without_sending_or_claiming_next_job(self):
        client=FakeClient([_job(8),_job(9)])
        sending_pulses=[]
        gestures=[]
        def heartbeat(state,job_id=None):
            if state=='sending':
                sending_pulses.append(job_id)
                if len(sending_pulses)==2:
                    raise SenderLeaseLost('lease revoked during preparation')
            return {'ok':True}
        client.heartbeat=heartbeat
        class GuardedQQ:
            def __init__(self,*_args,before_send=None):
                self.before_send=before_send
            def send(self,job):
                self.before_send()
                gestures.append(job['id'])
        with patch('film_share.sender_agent.SenderClient',return_value=client), patch('film_share.qq_desktop.QQDesktopSender',GuardedQQ):
            self.assertEqual(run(self.config_path),2)
        self.assertEqual(gestures,[])
        self.assertEqual(client.next_calls,[None])
        self.assertEqual(client.finished[0]['status'],'failed')


class BrowserSafetyTests(unittest.TestCase):
    def test_sender_rejects_a_different_chrome_profile_before_connecting(self):
        config = xhs_config(cdp_url='http://127.0.0.1:9222', profile_dir='C:/xhs-profile')
        driver = XiaohongshuBrowserDriver(config)
        with patch('film_share.xiaohongshu_browser._profile_matches', return_value=False), \
             patch.dict(sys.modules, {'playwright.sync_api': types.SimpleNamespace(
                 sync_playwright=unittest.mock.Mock(side_effect=AssertionError('browser connected')))}):
            with self.assertRaisesRegex(DriverNotConfigured, '资料目录'):
                driver._open()

    def test_sender_reuses_unique_same_origin_page_when_configured_url_changed(self):
        config = xhs_config(cdp_url='http://127.0.0.1:9222', profile_dir='C:/xhs-profile', page_url='https://www.xiaohongshu.com/chat/old')
        driver = XiaohongshuBrowserDriver(config)

        class FakePage:
            def __init__(self, url):
                self.url = url

        class FakeContext:
            def __init__(self, page):
                self.pages = [page]

        page = FakePage('https://www.xiaohongshu.com/chat/current')
        context = FakeContext(page)
        class FakeBrowser:
            contexts = [context]

        class FakeChromium:
            def connect_over_cdp(self, *_args, **_kwargs):
                return FakeBrowser()

        class FakeRuntime:
            chromium = FakeChromium()
            def stop(self):
                pass

        class FakePlaywright:
            def start(self):
                return FakeRuntime()

        with patch('film_share.xiaohongshu_browser._profile_matches', return_value=True), \
             patch.dict(sys.modules, {'playwright.sync_api': types.SimpleNamespace(sync_playwright=FakePlaywright)}):
            self.assertIs(driver._open(), page)
        driver._close()

    def test_diagnosis_without_cdp_never_starts_a_browser(self):
        driver=XiaohongshuBrowserDriver(xhs_config())
        with patch.object(driver,'_open',side_effect=AssertionError('browser opened')):
            result=driver.diagnose(xhs_job())
        self.assertFalse(result['ready'])
        self.assertIn('CDP',result['issues'][0])

    def test_diagnosis_does_not_call_ready_before_calibration(self):
        config=xhs_config(cdp_url='http://127.0.0.1:9222',calibrated=False)
        driver=XiaohongshuBrowserDriver(config)
        with patch.object(driver,'_open',side_effect=AssertionError('browser opened')):
            result=driver.diagnose(xhs_job())
        self.assertFalse(result['ready'])
        self.assertFalse(result['calibrated'])
        self.assertIn('校准',result['issues'][0])

    def test_diagnosis_reads_target_and_draft_without_clicking_or_sending(self):
        page=ChatPage()
        page.draft='existing private draft'
        page.messages=['existing private message']
        driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity',cdp_url='http://127.0.0.1:9222'))
        with patch.object(driver,'_open',return_value=page):
            result=driver.diagnose(xhs_job())
        self.assertFalse(result['ready'])
        self.assertTrue(result['checks']['target_identity'])
        self.assertTrue(result['checks']['composer_editable'])
        self.assertFalse(result['checks']['draft_empty'])
        self.assertNotIn('existing private',json.dumps(result))
        self.assertEqual(page.draft,'existing private draft')
        self.assertEqual(page.messages,['existing private message'])
        self.assertEqual(page.clicks,[])
        self.assertEqual(page.presses,[])

    def test_diagnosis_rejects_wrong_target_name_before_reading_draft(self):
        page=ChatPage(name='其他群', identity='group-23')
        driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity',cdp_url='http://127.0.0.1:9222'))
        with patch.object(driver,'_open',return_value=page):
            result=driver.diagnose(xhs_job())
        self.assertFalse(result['ready'])
        self.assertFalse(result['checks']['group_unique'])
        self.assertEqual(page.composer_accesses,0)
        self.assertEqual(page.clicks,[])

    def test_contenteditable_messages_do_not_use_input_value(self):
        page=ChatPage()
        class EditableLocator(ChatLocator):
            def evaluate(self,_script):
                return {'tag': 'DIV', 'editable': True}
            def input_value(self):
                raise RuntimeError('not an input, textarea or select')
        original=page.locator
        page.locator=lambda selector: EditableLocator(page,selector) if selector=='composer' else original(selector)
        driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity'))
        with patch.object(driver,'_open',return_value=page):
            driver.send({**xhs_job(),'text':'first line\nsecond line'})
        self.assertEqual(page.messages,['first line\nsecond line'])
        self.assertEqual(page.draft,'')

    def test_multiline_windows_text_is_normalized_for_fill_and_echo(self):
        for text in ('first\r\nsecond','first\rsecond'):
            with self.subTest(text=text):
                page=ChatPage()
                driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity'))
                with patch.object(driver,'_open',return_value=page):
                    driver.send({**xhs_job(),'text':text})
                self.assertEqual(page.messages,['first\nsecond'])

    def test_rendered_echo_can_collapse_a_line_break(self):
        page = ChatPage()
        driver = XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity'))
        original_inner_text = ChatLocator.inner_text

        def collapsed_inner_text(locator, **kwargs):
            value = original_inner_text(locator, **kwargs)
            return value.replace('\n', ' ', 1) if locator.kind == 'messages' else value

        with patch.object(driver, '_open', return_value=page), patch.object(ChatLocator, 'inner_text', collapsed_inner_text):
            driver.send({**xhs_job(), 'text': 'first\nsecond\nthird'})
        self.assertEqual(page.messages, ['first\nsecond\nthird'])

    def test_missing_first_break_still_requires_a_new_complete_self_echo(self):
        from film_share.sender_agent import DeliveryUnknown
        text = '示例更新\n新增第3集\nhttps://example.invalid/share\n核对时间'
        rendered = text.replace('\n', '', 1)
        for echo in (rendered, None, rendered.replace('/share', '/other'), rendered.replace('新增', '')):
            with self.subTest(echo=echo):
                page = ChatPage()
                page.messages = [rendered]
                driver = XiaohongshuBrowserDriver(xhs_config(send_wait_ms=20))
                def press(locator, key):
                    page.draft = ''
                    if echo is not None:
                        page.messages.append(echo)
                with patch.object(driver, '_open', return_value=page), patch.object(ChatLocator, 'press', press):
                    if echo == rendered:
                        driver.send({**xhs_job(), 'text': text})
                    else:
                        with self.assertRaises(DeliveryUnknown):
                            driver.send({**xhs_job(), 'text': text})

    def test_lost_sender_lease_stops_before_browser_send_gesture(self):
        page=ChatPage()
        def reject(): raise SenderLeaseLost('lease revoked')
        driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity'),before_send=reject)
        with patch.object(driver,'_open',return_value=page):
            with self.assertRaises(SenderLeaseLost):
                driver.send(xhs_job())
        self.assertEqual(page.presses,[])

    def test_group_identifier_changes_do_not_affect_name_only_send(self):
        page=ChatPage()
        driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity'),
            before_send=lambda:setattr(page,'identity','group-23'))
        with patch.object(driver,'_open',return_value=page):
            driver.send(xhs_job())
        self.assertEqual(page.messages,['影视更新'])

    def test_unused_group_identifier_does_not_block_send(self):
        page=ChatPage(identity='group-23')
        driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity'))
        with patch.object(driver,'_open',return_value=page):
            driver.send(xhs_job())
        self.assertEqual(page.composer_accesses,1)
        self.assertEqual(page.messages,['影视更新'])

    def test_exact_visible_identity_allows_send(self):
        page=ChatPage()
        driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity'))
        with patch.object(driver,'_open',return_value=page):
            driver.send(xhs_job())
        self.assertEqual(page.messages,['影视更新'])

    def test_multiple_group_targets_wait_for_each_selected_header(self):
        page = MultiGroupPage()
        driver = XiaohongshuBrowserDriver(xhs_config())
        with patch.object(driver, '_open', return_value=page):
            driver.send({**xhs_job('group-22'), 'target_name': '第一群', 'text': '影视更新'})
            driver.send({**xhs_job('group-23'), 'target_name': '第二群', 'text': '第二群更新'})
        self.assertEqual(page.clicks, ['第一群', '第二群'])
        self.assertEqual(page.messages, ['影视更新', '第二群更新'])

    def test_name_only_identity_is_sufficient(self):
        page=ChatPage(identity='影视群')
        driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity'))
        with patch.object(driver,'_open',return_value=page):
            driver.send(xhs_job('影视群'))
        self.assertEqual(page.messages,['影视更新'])

    def test_legacy_binding_configuration_is_ignored_for_name_only_targets(self):
        binding={'name':'影视群','identifier':'group-22','page_url':'https://www.xiaohongshu.com/explore'}
        for changed in ({}, {'identifier':'group-23'}, {'name':'其他群'}, {'page_url':'https://www.xiaohongshu.com/other'}):
            with self.subTest(changed=changed):
                page=ChatPage()
                driver=XiaohongshuBrowserDriver(xhs_config(bound_targets=[{**binding,**changed}]))
                with patch.object(driver,'_open',return_value=page):
                    driver.send(xhs_job())
                self.assertEqual(len(page.presses),1)

    def test_identifier_change_during_fill_does_not_stop_name_only_send(self):
        page=ChatPage()
        page.on_fill=lambda:setattr(page,'identity','group-23')
        driver=XiaohongshuBrowserDriver(xhs_config(group_identity_selector='identity'))
        with patch.object(driver,'_open',return_value=page):
            driver.send(xhs_job())
        self.assertEqual(page.presses,['Enter'])

    def test_poster_job_is_rejected_before_browser_is_opened(self):
        driver=XiaohongshuBrowserDriver({'calibrated':True})
        with patch.object(driver,'_open',side_effect=AssertionError('browser opened')):
            with self.assertRaisesRegex(DriverNotConfigured,'图片'):
                driver.send({**_job(),'target_channel':'xiaohongshu','poster_path':'poster.png'})

    def test_missing_selectors_are_rejected_before_browser_is_opened(self):
        driver=XiaohongshuBrowserDriver({'calibrated':True})
        with patch.object(driver,'_open',side_effect=AssertionError('browser opened')):
            with self.assertRaisesRegex(DriverNotConfigured,'选择器'):
                driver.send({**_job(),'target_channel':'xiaohongshu'})

    def test_cdp_reuses_matching_tab_without_navigation_or_closing_user_context(self):
        class Page:
            url='https://www.xiaohongshu.com/explore'
            def goto(self,*_args,**_kwargs):
                raise AssertionError('existing tab navigated')
            def locator(self,_selector):
                raise DriverNotConfigured('page has no calibrated groups')
        class Context:
            pages=[Page()]
            def close(self): raise AssertionError('user browser closed')
        class BrowserType:
            calls=[]
            def connect_over_cdp(self,endpoint,**kwargs):
                self.calls.append((endpoint,kwargs))
                return types.SimpleNamespace(contexts=[Context()])
            def launch_persistent_context(self,*_args,**_kwargs):
                raise AssertionError('launched another browser')
        runtime=types.SimpleNamespace(chromium=BrowserType(),stopped=False)
        runtime.stop=lambda: setattr(runtime,'stopped',True)
        module=types.SimpleNamespace(sync_playwright=lambda: types.SimpleNamespace(start=lambda:runtime))
        config={'calibrated':True,'cdp_url':'http://localhost:9222','profile_dir':'C:/xhs-profile',**{key:key for key in ('group_selector','chat_header_selector','composer_selector','sent_message_selector')}}
        with patch.dict(sys.modules,{'playwright.sync_api':module}), \
             patch('film_share.xiaohongshu_browser._profile_matches', return_value=True):
            with self.assertRaisesRegex(DriverNotConfigured,'calibrated groups'):
                XiaohongshuBrowserDriver(config).send({**_job(),'target_channel':'xiaohongshu'})
        self.assertEqual(runtime.chromium.calls,[('http://127.0.0.1:9222',{'timeout':10000})])
        self.assertTrue(runtime.stopped)

    def test_cleanup_failure_preserves_original_pre_send_error(self):
        driver=XiaohongshuBrowserDriver({'calibrated':True,**{key:key for key in ('group_selector','chat_header_selector','composer_selector','sent_message_selector')}})
        def fail_open():
            driver._context=types.SimpleNamespace(close=lambda: (_ for _ in ()).throw(RuntimeError('cleanup failed')))
            raise DriverNotConfigured('original reason')
        with patch.object(driver,'_open',side_effect=fail_open):
            with self.assertRaisesRegex(DriverNotConfigured,'original reason'):
                driver.send(_job())


class HealthAndAtomicWriteTests(unittest.TestCase):
    @staticmethod
    def windows_access_error(code):
        error = PermissionError('state file is temporarily in use')
        error.winerror = code
        return error

    def test_transient_windows_replace_conflicts_publish_complete_new_json(self):
        original_replace = os.replace
        for code in (5, 32, 33):
            for conflicts in (1, 3):
                with self.subTest(winerror=code, conflicts=conflicts), tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / 'state.json'
                    _atomic_json(path, {'state': 'old'})
                    attempts, delays = [], []
                    def replace_after_conflict(source, target):
                        attempts.append((source, target))
                        if len(attempts) <= conflicts:
                            raise self.windows_access_error(code)
                        original_replace(source, target)
                    with patch('film_share.sender_agent.os.replace', side_effect=replace_after_conflict), \
                         patch('film_share.sender_agent.time.sleep', side_effect=delays.append):
                        try:
                            _atomic_json(path, {'state': 'new'})
                        except OSError as error:
                            self.fail(f'temporary Windows conflict was not retried: {error.winerror}')
                    self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'state': 'new'})
                    self.assertEqual(len(attempts), conflicts + 1)
                    self.assertEqual(len(delays), conflicts)
                    self.assertTrue(all(delay > 0 for delay in delays))
                    self.assertLessEqual(sum(delays), 0.5)
                    self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_persistent_windows_replace_conflict_is_bounded_and_preserves_previous_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.json'
            _atomic_json(path, {'state': 'old'})
            conflict = self.windows_access_error(5)
            with patch('film_share.sender_agent.os.replace', side_effect=conflict) as replace, \
                 patch('film_share.sender_agent.time.sleep') as sleep:
                with self.assertRaises(PermissionError) as raised:
                    _atomic_json(path, {'state': 'new'})
            self.assertIs(raised.exception, conflict)
            self.assertEqual(replace.call_count, 5)
            self.assertEqual(sleep.call_count, 4)
            self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), 0.5)
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'state': 'old'})
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_other_replace_errors_remain_immediately_visible(self):
        for error in (OSError('disk failure'), PermissionError('not a Windows sharing error'), self.windows_access_error(112)):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'state.json'
                _atomic_json(path, {'state': 'old'})
                with patch('film_share.sender_agent.os.replace', side_effect=error) as replace, \
                     patch('film_share.sender_agent.time.sleep') as sleep:
                    with self.assertRaises(OSError) as raised:
                        _atomic_json(path, {'state': 'new'})
                self.assertIs(raised.exception, error)
                self.assertEqual(replace.call_count, 1)
                sleep.assert_not_called()
                self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'state': 'old'})
                self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_known_rejection_remains_latched_before_send_even_if_connection_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            client=FakeClient()
            client.instance_id='instance-123'
            health=_AgentHealth(client,Path(directory)/'status.json')
            health.update('sending',8)
            def reject(*_args): raise SenderLeaseLost('lease revoked')
            client.heartbeat=reject
            with self.assertRaises(SenderLeaseLost):
                health.pulse()
            client.heartbeat=lambda *_args:{'ok':True}
            with self.assertRaises(SenderLeaseLost):
                health.authorize_send()

    def test_slow_heartbeat_never_reverts_newer_sending_state(self):
        with tempfile.TemporaryDirectory() as directory:
            client=FakeClient()
            client.instance_id='instance-123'
            health=_AgentHealth(client,Path(directory)/'status.json')
            client.heartbeat=lambda *_args: health.update('sending',19)
            health.pulse()
            status=json.loads(Path(directory,'status.json').read_text(encoding='utf-8'))
            self.assertEqual((status['state'],status['job_id']),('sending',19))

    def test_failed_replace_preserves_complete_previous_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'state.json'
            _atomic_json(path,{'state':'old'})
            with patch('film_share.sender_agent.os.replace',side_effect=OSError('disk failure')):
                with self.assertRaises(OSError):
                    _atomic_json(path,{'state':'new'})
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')),{'state':'old'})
            self.assertEqual(list(Path(directory).glob('*.tmp')),[])


class LocalPairingTests(unittest.TestCase):
    def test_failed_config_publication_does_not_rotate_existing_token(self):
        from film_share.web_services import WebApp
        with tempfile.TemporaryDirectory() as directory:
            app=WebApp(Path(directory)/'data')
            try:
                token=app.pair_sender_agent()['token']
                with patch('film_share.sender_agent._atomic_json',side_effect=OSError('disk full'),create=True):
                    with self.assertRaises(OSError):
                        pair_local(Path(directory)/'sender.json',Path(directory)/'data')
                self.assertTrue(app.sender_agent_authorized(token))
                self.assertFalse(Path(directory,'sender.json').exists())
            finally:
                app.deliveries.close()


if __name__ == "__main__":
    unittest.main()
