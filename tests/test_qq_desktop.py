import unittest
import tempfile
import json
import sys
import importlib.util
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from film_share.qq_desktop import QQDesktopSender, qq_window, chat_header, region_text, search_query_visible, _click_search_edit, new_message_visible, search_results,job_signature,delivery_warning
from film_share.sender_transport import SenderLeaseLost
from film_share.qq_desktop import _group_search_item, _own_message_count, _header_bounds


def word(text, x, y, width=20, height=16):
    return dict(text=text, x=x, y=y, width=width, height=height)


def frame(*lines):
    return {'width': 1200, 'height': 800, 'lines': [
        {'text': ' '.join(w['text'] for w in words), 'words': words} for words in lines
    ]}


class QQIdentityTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('PIL') is not None,
                         'Pillow is required for image layout checks')
    def test_narrow_sidebar_detects_chat_heading_but_not_sidebar_names(self):
        from PIL import Image, ImageDraw
        from film_share.qq_desktop import _chat_divider
        image = Image.new('RGB', (1493, 1002), '#f7d4e7')
        draw = ImageDraw.Draw(image)
        draw.rectangle((354, 59, 355, 650), fill='#eed0e0')
        edge = _chat_divider(image)
        self.assertEqual(edge, 356)
        data = frame([word('123', 383, 91), word('（3）', 435, 92)],
                     [word('456(8)', 200, 92)], [word('789(4)', 383, 170)])
        data.update(width=image.width, height=image.height, chat_left=edge / image.width)
        self.assertTrue(chat_header(data, '123'))
        self.assertFalse(chat_header(data, '12'))
        self.assertFalse(chat_header(data, '456'))
        self.assertFalse(chat_header(data, '789'))
        data['layout'] = {'header': [.32, .065, .75, .14]}
        self.assertFalse(chat_header(data, '123'))
        draw.line((420, 0, 420, 999), fill='black')
        self.assertIsNone(_chat_divider(image))

    def test_missing_main_window_has_actionable_failure_before_any_input(self):
        desktop=SimpleNamespace(windows=lambda **_kwargs:[])
        with patch('film_share.qq_desktop.os.name','nt'), patch.dict(sys.modules,{'pywinauto':SimpleNamespace(Desktop=lambda **_kwargs:desktop)}), patch('film_share.qq_desktop._send_keys') as keys:
            with self.assertRaisesRegex(RuntimeError,'未找到已登录且可见的 QQ 主窗口，请打开并登录 QQ 后重试；消息未发送'):
                QQDesktopSender().send({'id':1,'target_channel':'qq','target_name':'123','target_identifier':'123','text':'测试'})
            keys.assert_not_called()

    def test_multiple_main_windows_are_a_distinct_failure(self):
        desktop=SimpleNamespace(windows=lambda **_kwargs:[object(),object()])
        with patch('film_share.qq_desktop.os.name','nt'), patch.dict(sys.modules,{'pywinauto':SimpleNamespace(Desktop=lambda **_kwargs:desktop)}):
            with self.assertRaisesRegex(RuntimeError,'找到 2 个 QQ 主窗口，无法确定发送窗口；请保留唯一的已登录主窗口后重试；消息未发送'):
                qq_window()

    def test_lost_sender_lease_stops_before_qq_send_gesture(self):
        job={'id':1,'target_channel':'qq','target_name':'123','target_identifier':'123','text':'影视更新'}
        before=frame([word('123',406,76),word('(3)',450,76)])
        gestures=[]
        def reject(): raise SenderLeaseLost('lease revoked')
        with tempfile.TemporaryDirectory() as directory:
            driver=QQDesktopSender(output_dir=directory,before_send=reject)
            with patch.dict(sys.modules,{'pyperclip':SimpleNamespace(copy=lambda _value:None)}), patch.object(driver,'_window'), patch.object(driver,'select_group'), patch.object(driver,'_draft',return_value=job['text']), patch.object(driver,'_snapshot',return_value=before), patch('film_share.qq_desktop.time.sleep'), patch('film_share.qq_desktop._send_keys',side_effect=lambda key,*_args:gestures.append(key)):
                with self.assertRaises(SenderLeaseLost):
                    driver.send(job)
        self.assertEqual(gestures,[])

    def test_exact_group_title_and_member_count_required(self):
        data = frame([word('123', 406, 76), word('（',450,77),word('3',457,76),word('）',469,77)])
        self.assertTrue(chat_header(data, '123'))
        self.assertFalse(chat_header(data, '12'))
        self.assertFalse(chat_header(data, '1234'))
        self.assertFalse(chat_header(frame([word('123',406,76)]), '123'))

    def test_split_chinese_name_is_joined_exactly(self):
        data = frame([word('测',406,76), word('试',425,76), word('群',444,76), word('(3)',465,76)])
        self.assertTrue(chat_header(data,'测试群'))
        self.assertFalse(chat_header(data,'测试'))

    def test_thin_horizontal_ocr_glyph_is_hyphen_only_in_message_content(self):
        data = frame([word('Binding',590,380,62),word('QQ',660,380),word('test',690,380),
                      word('20261107',735,380,80),word('一',817,388,6,1),word('173039',825,380,60)])
        self.assertIn('20261107-173039',region_text(data,'messages').replace(' ',''))
        self.assertNotIn('-',region_text(frame([word('一',590,380,18,16)]),'messages'))

    def test_draft_and_sidebar_never_count_as_message_echo(self):
        data = frame([word('Binding',409,598,62),word('QQ',478,598)],
                     [word('Binding QQ',151,323,90)])
        self.assertFalse(new_message_visible(frame(), data,'Binding QQ'))

    def test_old_identical_message_is_not_new_confirmation(self):
        before=frame([word('Binding QQ test',590,380,200)])
        self.assertFalse(new_message_visible(before,before,'Binding QQ test'))
        after=frame([word('Binding QQ test',590,380,200)], [word('Binding QQ test',590,450,200)])
        self.assertTrue(new_message_visible(before,after,'Binding QQ test'))

    def test_search_result_requires_exact_group_name_and_member_count(self):
        data=frame([word('测',160,464),word('试',180,464),word('群',200,464),word('〔',220,464),word('3',230,464),word('人',240,464)])
        self.assertEqual(len(search_results(data,'测试群')),1)
        self.assertEqual(len(search_results(data,'测试')),0)
        contact=frame([word('测试群',160,240)])
        self.assertEqual(search_results(contact,'测试群'),[])

    def test_search_query_visible_uses_rendered_search_region(self):
        data = frame([word('1035585513', 140, 80, 110)])
        self.assertTrue(search_query_visible(data, '1035585513'))
        self.assertFalse(search_query_visible(data, '1035585514'))
        self.assertFalse(search_query_visible(data, '103558551'))

    def test_search_control_value_accepts_uia_edit_value(self):
        from film_share.qq_desktop import _search_control_value
        class Item:
            element_info = SimpleNamespace(control_type='Edit')
            def rectangle(self): return SimpleNamespace(left=140, top=80, width=lambda: 100, height=lambda: 20)
            def window_text(self): return '1035585513'
        class Window:
            def rectangle(self): return SimpleNamespace(left=0, top=0, width=lambda: 1200, height=lambda: 800)
            def descendants(self): return [Item()]
        self.assertTrue(_search_control_value(Window(), '1035585513'))

    def test_search_click_targets_uia_edit_center(self):
        clicks=[]
        class Item:
            element_info = SimpleNamespace(control_type='Edit')
            def rectangle(self): return SimpleNamespace(left=140, top=80, width=lambda: 100, height=lambda: 20)
            def window_text(self): return ''
        class Window:
            handle=1
            def rectangle(self): return SimpleNamespace(left=0, top=0, width=lambda: 1200, height=lambda: 800)
            def descendants(self): return [Item()]
            def click_input(self, **kwargs): clicks.append(kwargs['coords'])
        with patch('film_share.qq_desktop._foreground'):
            self.assertTrue(_click_search_edit(Window()))
        self.assertEqual(clicks, [(190, 90)])

    def test_identifier_only_search_shortcut_is_never_a_group(self):
        data = frame([word('87654321',160,240,90)])
        self.assertEqual(search_results(data, '测试群', '87654321'), [])

    def test_self_bubble_text_excludes_sidebar_other_members_drafts_and_partial_matches(self):
        def bubble(label, inner='container--self', outer='message-container--self', visible=True):
            return SimpleNamespace(window_text=lambda: label, is_visible=lambda: visible,
                rectangle=lambda: SimpleNamespace(left=600, right=800, top=200, bottom=240,
                                                  width=lambda:200, height=lambda:40),
                parent=lambda: SimpleNamespace(class_name=lambda:inner,
                    parent=lambda:SimpleNamespace(class_name=lambda:outer)))
        window = SimpleNamespace(descendants=lambda control_type: [
            bubble('示例'), bubble('示例', inner='draft'), bubble('示例', outer='preview'),
            bubble('示例', visible=False), bubble('示例文字'), bubble('示例', outer='message-container--other')],
            rectangle=lambda: SimpleNamespace(left=0, top=0, right=1200, bottom=800))
        self.assertEqual(_own_message_count(window, '示例'), 1)
        self.assertEqual(_own_message_count(window, '示'), 0)

    def test_group_item_requires_a_unique_visible_exact_name_number_and_group_role(self):
        def item(label, left=100, visible=True):
            return SimpleNamespace(window_text=lambda: label, is_visible=lambda: visible, is_enabled=lambda: True,
                rectangle=lambda: SimpleNamespace(left=left, top=180, right=left+310, bottom=250,
                                                  width=lambda:310, height=lambda:70))
        target = item('示例（87654321） 群聊')
        candidates = [item('87654321'), item('示例(87654321)联系人'), item('示例(876543210)群聊'),
                      item('示例(87654321)群聊', 680), item('示例(87654321)群聊', visible=False)]
        window = SimpleNamespace(descendants=lambda control_type: candidates if control_type == 'ListItem' else [],
            rectangle=lambda: SimpleNamespace(left=0, top=0, bottom=800, width=lambda:1200, height=lambda:800))
        self.assertIsNone(_group_search_item(window, '示例', '87654321'))
        candidates.append(target)
        self.assertIs(_group_search_item(window, '示例', '87654321'), target)
        with self.assertRaisesRegex(RuntimeError, '名称'):
            _group_search_item(window, '别名', '87654321')
        candidates.append(item('示例(87654321)群聊'))
        with self.assertRaisesRegex(RuntimeError, '唯一'):
            _group_search_item(window, '示例', '87654321')

    def test_verify_requires_a_baseline_bound_to_this_job(self):
        job={'id':1,'target_channel':'qq','target_name':'123','target_identifier':'123','text':'Binding QQ test'}
        with tempfile.TemporaryDirectory() as root:
            driver=QQDesktopSender(output_dir=root)
            with patch.object(driver,'_window') as window:
                with self.assertRaisesRegex(RuntimeError,'缺少'):
                    driver.verify(job)
                window.assert_not_called()
            Path(root,'job-1-attempt.json').write_text(json.dumps({'signature':job_signature(job)}))
            old=frame([word('123',406,76),word('(3)',450,76)], [word('Binding QQ test',590,380,200)])
            Path(root,'job-1-before.json').write_text(json.dumps(old))
            with patch.object(driver,'_window'),patch.object(driver,'_snapshot',return_value=old),patch.object(driver,'_draft',return_value=''):
                with self.assertRaisesRegex(RuntimeError,'新增'):
                    driver.verify(job)
                job['attempts'] = 1
                record = {'signature':job_signature(job), 'self_count':1, 'attempts':1}
                Path(root,'job-1-attempt.json').write_text(json.dumps(record))
                with patch('film_share.qq_desktop._own_message_count',return_value=1):
                    with self.assertRaisesRegex(RuntimeError,'新增'):
                        driver.verify(job)
                with patch('film_share.qq_desktop._own_message_count',return_value=2):
                    self.assertEqual(driver.verify(job)['method'], 'qq-uia-readonly')
                    with self.assertRaisesRegex(RuntimeError,'不匹配'):
                        driver.verify({**job,'attempts':2})

    def test_visible_error_indication_rejects_echo(self):
        self.assertTrue(delivery_warning({'text':'网 络 连 接 已 断 开'}))
        self.assertFalse(delivery_warning({'text':'Binding QQ test'}))

    def test_large_member_counts_and_scaled_search_rows(self):
        self.assertTrue(chat_header(frame([word('测试群',406,76),word('(999+)',480,76)]),'测试群'))
        data = {'width':1800,'height':1200,'lines':[
            {'words':[word('测试群',240,696,90,24),word('(999+人)',345,696,90,24)]}]}
        self.assertEqual(len(search_results(data,'测试群')),1)

    def test_window_is_not_resized_and_unscaled_aspect_requires_calibration(self):
        class Window:
            def set_focus(self): pass
            def rectangle(self):
                return SimpleNamespace(width=lambda:1800,height=lambda:1200)
        driver=QQDesktopSender()
        with patch('film_share.qq_desktop.qq_window',return_value=Window()):
            self.assertIsInstance(driver._window(),Window)
        class WideWindow(Window):
            def rectangle(self):
                return SimpleNamespace(width=lambda:1800,height=lambda:800)
        with patch('film_share.qq_desktop.qq_window',return_value=WideWindow()):
            with self.assertRaisesRegex(RuntimeError,'校准'):
                driver._window()

    def test_layout_override_changes_only_named_region(self):
        data=frame([word('测试群',700,170),word('(3)',770,170)])
        data['layout']={'header':[.5,.2,.9,.3]}
        self.assertTrue(chat_header(data,'测试群'))
        self.assertFalse(chat_header(frame([word('测试群',700,170),word('(3)',770,170)]),'测试群'))

    def test_header_button_tracks_narrow_sidebar_without_matching_a_contact_preview(self):
        button = SimpleNamespace(class_name=lambda:'chat-header__contact-name', is_visible=lambda:True,
            rectangle=lambda:SimpleNamespace(left=400, top=160, right=540, bottom=200,
                                             width=lambda:140, height=lambda:40))
        buttons = [button]
        window = SimpleNamespace(descendants=lambda control_type:buttons,
            rectangle=lambda:SimpleNamespace(left=100, top=100, width=lambda:1200, height=lambda:800))
        data = frame([word('示例群',305,72),word('(3)',383,72)], [word('同名群(3)',150,75)])
        data['layout'] = {'header': _header_bounds(window, data)}
        self.assertTrue(chat_header(data, '示例群'))
        self.assertFalse(chat_header(data, '同名群'))
        self.assertIsNone(_header_bounds(window, data))
        buttons.append(button)
        self.assertIsNone(_header_bounds(window, {}))

    def test_identity_binding_and_accessible_group_id_are_exact(self):
        driver=QQDesktopSender({'bound_targets':[{'name':'测试群','identifier':'87654321'}]})
        self.assertTrue(driver._target_bound('测试群','87654321'))
        self.assertFalse(driver._target_bound('同名群','87654321'))
        self.assertFalse(driver._target_bound('测试群','8765432'))
        driver.config['group_info_id_automation_id']='group-id-field'
        window=SimpleNamespace(descendants=lambda:[SimpleNamespace(
            element_info=SimpleNamespace(automation_id='group-id-field'),
            window_text=lambda:'群号：87654321')])
        self.assertTrue(driver._verify_group_info(window,'测试群','87654321'))
        self.assertFalse(driver._verify_group_info(window,'测试群','8765432'))
        driver.config['group_info_id_automation_id']='unrelated-field'
        self.assertFalse(driver._verify_group_info(window,'测试群','87654321'))

    def test_hidden_id_requires_explicit_matching_binding_and_duplicate_names_still_stop(self):
        class Clipboard:
            value=''
            query=''
            def copy(self,value): self.value=value
            def paste(self): return self.value
        def select(driver, results):
            clipboard=Clipboard()
            window=SimpleNamespace(click_input=lambda **_kwargs:None,
                rectangle=lambda:SimpleNamespace(width=lambda:1200,height=lambda:800))
            def keys(key,window):
                if key=='^v': clipboard.query=clipboard.value
                if key=='^c': clipboard.value=clipboard.query
            query_frame = frame([word('87654321', 140, 80)])
            with patch.dict(sys.modules,{'pyperclip':clipboard}), patch('film_share.qq_desktop._foreground'), patch('film_share.qq_desktop._send_keys',side_effect=keys), patch('film_share.qq_desktop.time.sleep'), patch.object(driver,'_window',return_value=window), patch.object(driver,'_snapshot',side_effect=[frame([word('搜索',140,80)]), query_frame, results]), patch.object(driver,'_wait_snapshot',return_value=frame([word('测试群',406,76),word('(3)',480,76)])):
                return driver.select_group('测试群','87654321')
        result=frame([word('测试群(3人)',160,240,110)])
        with self.assertRaisesRegex(RuntimeError,'群号'):
            select(QQDesktopSender(),result)
        unrelated_id=frame([word('测试群(3人)',160,240,110)],
                           [word('另一个群(8人)',160,270,110)],
                           [word('87654321',160,294,90)])
        with self.assertRaisesRegex(RuntimeError,'群号'):
            select(QQDesktopSender(),unrelated_id)
        bound=QQDesktopSender({'bound_targets':[{'name':'测试群','identifier':'87654321'}]})
        self.assertTrue(chat_header(select(bound,result),'测试群'))
        duplicate=frame([word('测试群(3人)',160,240,110)],[word('测试群(8人)',160,330,110)])
        with self.assertRaisesRegex(RuntimeError,'唯一'):
            select(bound,duplicate)


if __name__ == '__main__':
    unittest.main()
