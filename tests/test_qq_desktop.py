import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch

from film_share.qq_desktop import QQDesktopSender, chat_header, region_text, new_message_visible, search_results,job_signature,delivery_warning


def word(text, x, y, width=20, height=16):
    return dict(text=text, x=x, y=y, width=width, height=height)


def frame(*lines):
    return {'width': 1200, 'height': 800, 'lines': [
        {'text': ' '.join(w['text'] for w in words), 'words': words} for words in lines
    ]}


class QQIdentityTests(unittest.TestCase):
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

    def test_visible_error_indication_rejects_echo(self):
        self.assertTrue(delivery_warning({'text':'网 络 连 接 已 断 开'}))
        self.assertFalse(delivery_warning({'text':'Binding QQ test'}))


if __name__ == '__main__':
    unittest.main()
