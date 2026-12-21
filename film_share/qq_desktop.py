"""QQ NT desktop inspection and sending for the standalone Windows agent."""
from __future__ import annotations

import os
import json
import asyncio
import subprocess
import time
import unicodedata
import re
import hashlib
from collections import Counter
from pathlib import Path


class QQDeliveryUnknown(RuntimeError):
    """The send gesture may have happened but QQ did not confirm the bubble."""


def qq_window(config=None):
    if os.name != "nt":
        raise RuntimeError("QQ 执行端需要 Windows 桌面")
    from pywinauto import Desktop
    config = config or {}
    windows = Desktop(backend="win32").windows(title_re=config.get("window_title_re", r"^QQ$"), visible_only=True)
    if not windows:
        raise RuntimeError("未找到已登录且可见的 QQ 主窗口，请打开并登录 QQ 后重试；消息未发送")
    if len(windows) != 1:
        raise RuntimeError(f"找到 {len(windows)} 个 QQ 主窗口，无法确定发送窗口；请保留唯一的已登录主窗口后重试；消息未发送")
    window = windows[0]
    if window.is_minimized():
        window.restore()
    return Desktop(backend="uia").window(handle=window.handle).wrapper_object()


def diagnose(config=None):
    window = qq_window(config)
    controls = window.descendants()
    return {
        "window_title": window.window_text(),
        "window_handle": window.handle,
        "control_count": len(controls),
        "control_types": dict(Counter(item.element_info.control_type for item in controls)),
        "controls": [
            {"type": item.element_info.control_type,
             "name": item.window_text()[:400],
             "automation_id": item.element_info.automation_id,
             "class_name": item.element_info.class_name,
             "rectangle": [item.rectangle().left, item.rectangle().top, item.rectangle().right, item.rectangle().bottom]}
            for item in controls
        ],
    }


def capture_ocr(output_dir="data/sender", config=None):
    directory = Path(output_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    window = qq_window(config)
    window.set_focus()
    time.sleep(0.4)
    import win32gui
    if win32gui.GetForegroundWindow() != window.handle:
        raise RuntimeError("QQ 无法获得前台焦点，已停止窗口识别")
    image = window.capture_as_image()
    image.save(directory / "qq-current.png")
    data = asyncio.run(recognize_image(directory / "qq-current.png"))
    data.update(width=image.width, height=image.height, layout=dict((config or {}).get('layout', {})))
    if bounds := _header_bounds(window, data):
        data['layout']['header'] = bounds
    divider = _chat_divider(image)
    if divider is not None:
        data['chat_left'] = divider / image.width
    (directory / "qq-ocr.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def _plain(value):
    """Normalize OCR text for identity checks without changing stored messages."""
    value = unicodedata.normalize("NFKC", str(value or ""))
    return "".join(value.split())


def _words(data):
    return [word for line in data.get("lines", []) for word in line.get("words", [])]


def _point(window, word):
    return (int(word["x"] + word["width"] / 2),
            int(word["y"] + word["height"] / 2))


def _click(window, word):
    _foreground(window)
    window.click_input(coords=_point(window, word))


def _word_matches(data, text, *, min_y=0, max_y=None, min_x=0, max_x=None):
    wanted = _plain(text)
    found = []
    for word in _words(data):
        x, y = float(word.get("x", 0)), float(word.get("y", 0))
        if _plain(word.get("text")) != wanted or y < min_y:
            continue
        if max_y is not None and y > max_y:
            continue
        if x < min_x or (max_x is not None and x > max_x):
            continue
        found.append(word)
    return found


def _line_text(words):
    parts = []
    for word in words:
        text = word.get("text", "")
        # Chinese OCR labels a one-pixel horizontal ASCII hyphen as 一. Only
        # correct the measured line glyph; retain genuine Chinese characters.
        if text == "一" and float(word.get("height", 16)) <= 2 and float(word.get("width", 20)) <= 12:
            text = "-"
        parts.append(text)
    return " ".join(parts)


_REGIONS = {
    'header': (.32, .065, .75, .14),
    'messages': (.32, .145, .80, .665),
    'composer': (.32, .73, .80, .90),
    'search': (0, 0, .325, .1625),
    'results': (125/1200, 125/800, 370/1200, 730/800),
    'send': (700/1200, 700/800, 1, 1),
}


def _chat_divider(image):
    """Locate the unique narrow vertical separator shared by the header and chat body."""
    grey = image.convert('L')
    width, height = grey.size
    pixels = grey.load()
    step = max(3, round(width / 400))
    rows = [int(height * (0.075 + i * 0.02)) for i in range(25)]
    candidates = []
    for x in range(max(step, int(width * .18)), min(width - step, int(width * .5))):
        dark = light = 0
        for y in rows:
            center = pixels[x, y]
            left, right = pixels[x - step, y], pixels[x + step, y]
            dark += min(left, right) - center >= 5
            light += center - max(left, right) >= 5
        if max(dark, light) >= 23:
            candidates.append(x)
    if candidates and candidates[-1] - candidates[0] < step:
        return candidates[-1] + 1


def _region(data, name):
    bounds = data.get('layout', {}).get(name, _REGIONS[name])
    if name == 'header' and name not in data.get('layout', {}) and 'chat_left' in data:
        bounds = (data['chat_left'], *bounds[1:])
    if (not isinstance(bounds, (list, tuple)) or len(bounds) != 4
            or any(type(value) not in (int, float) for value in bounds)
            or not 0 <= bounds[0] < bounds[2] <= 1
            or not 0 <= bounds[1] < bounds[3] <= 1):
        raise RuntimeError(f'QQ {name} 区域校准无效，已停止')
    width, height = data.get('width', 1200), data.get('height', 800)
    return bounds[0]*width, bounds[1]*height, bounds[2]*width, bounds[3]*height


def _in_region(word, bounds):
    left, top, right, bottom = bounds
    return left <= word.get('x', 0) < right and top <= word.get('y', 0) < bottom


def _header_bounds(window, data):
    """Use the actual QQ NT header button when the sidebar width changes."""
    if 'header' in data.get('layout', {}):
        return None
    try:
        bounds = window.rectangle()
        buttons = [item for item in window.descendants(control_type='Button')
                   if 'chat-header__contact-name' in item.class_name().split() and item.is_visible()]
        if len(buttons) != 1:
            return None
        rect = buttons[0].rectangle()
        left, top = (rect.left - bounds.left) / bounds.width(), (rect.top - bounds.top) / bounds.height()
        right, bottom = (rect.right - bounds.left) / bounds.width(), (rect.bottom - bounds.top) / bounds.height()
        if (.18 <= left < right <= .85 and .04 <= top < bottom <= .17
                and rect.width() > 10 and rect.height() > 10):
            return (left, top, right, bottom)
    except Exception:
        return None


def chat_header(data, target):
    bounds = _region(data, 'header')
    matches = []
    for line in data.get("lines", []):
        words = [w for w in line.get("words", []) if _in_region(w, bounds)]
        if words:
            # In the newly exposed strip accept only a heading next to the divider.
            first_x = min(w["x"] for w in words)
            width = data.get('width', 1200)
            if ('chat_left' in data and 'header' not in data.get('layout', {})
                    and first_x < _REGIONS['header'][0] * width and first_x - bounds[0] > .04 * width):
                continue
            matches.append(_plain(_line_text(sorted(words, key=lambda w: w["x"]))))
    return sum(bool(re.fullmatch(re.escape(_plain(target)) + r"\([1-9]\d*\+?\)", value)) for value in matches) == 1


def region_text(data, region):
    bounds = _region(data, region)
    lines = []
    for line in data.get("lines", []):
        words = [word for word in line.get("words", []) if _in_region(word, bounds)]
        if words:
            lines.append((min(word["y"] for word in words), _line_text(sorted(words, key=lambda w: w["x"]))))
    return "\n".join(text for _, text in sorted(lines))


def search_query_visible(data, query):
    """Confirm a rendered QQ search query from the bounded OCR region."""
    wanted = _plain(query)
    return bool(wanted) and any(_plain(line) == wanted for line in region_text(data, "search").splitlines())


def _search_control_value(window, query):
    """Read the QQ search Edit control when UIA exposes a plain value."""
    wanted = _plain(query)
    try:
        bounds = window.rectangle()
        right = bounds.left + bounds.width() * _REGIONS['search'][2]
        bottom = bounds.top + bounds.height() * _REGIONS['search'][3]
        values = []
        for item in window.descendants():
            info = item.element_info
            rect = item.rectangle()
            if info.control_type != 'Edit' or rect.left >= right or rect.top >= bottom:
                continue
            value = _plain(item.window_text())
            if not value or not re.fullmatch(r'\d+', value):
                try:
                    value = _plain(item.get_value())
                except Exception:
                    pass
            if value:
                values.append(value)
        return wanted in values
    except Exception:
        return False


def new_message_visible(before, after, text):
    wanted = _plain(text)
    if not wanted or not _plain(region_text(after, "composer")) == "":
        return False
    old_count = _plain(region_text(before, "messages")).count(wanted)
    new_count = _plain(region_text(after, "messages")).count(wanted)
    return new_count > old_count


def _own_message_count(window, text):
    """Count exact visible QQ self bubbles, excluding sidebar previews and drafts."""
    if not hasattr(window, 'descendants'):
        return None
    wanted = text.replace('\r\n', '\n').strip()
    try:
        bounds = window.rectangle()
        count = 0
        for el in window.descendants(control_type='Text'):
            if el.window_text().replace('\r\n', '\n').strip() != wanted:
                continue
            rect = el.rectangle()
            if (not el.is_visible() or rect.width() <= 0 or rect.height() <= 0
                    or rect.top < bounds.top or rect.bottom > bounds.bottom
                    or rect.left < bounds.left or rect.right > bounds.right):
                continue
            parent = el.parent()
            if ('container--self' in parent.class_name().split()
                    and 'message-container--self' in parent.parent().class_name().split()):
                count += 1
        return count
    except Exception:
        return None


def _group_search_item(window, target, identifier):
    """Match one visible QQ NT group list item, excluding the numeric web search entry."""
    if not identifier or not hasattr(window, 'descendants'):
        return None
    expected = f'{_plain(target)}({_plain(identifier)})群聊'
    bounds = window.rectangle()
    matches = []
    for item in window.descendants(control_type='ListItem'):
        rect = item.rectangle()
        if (not item.is_visible() or not item.is_enabled() or rect.width() <= 0 or rect.height() <= 0
                or not 0 <= rect.left - bounds.left < bounds.width() * .32
                or not .15 * bounds.height() <= rect.top - bounds.top < .92 * bounds.height()
                or rect.right > bounds.left + bounds.width() * .5 or rect.bottom > bounds.bottom):
            continue
        label = _plain(item.window_text())
        if label == expected:
            matches.append(item)
        elif label.endswith(f'({_plain(identifier)})群聊'):
            raise RuntimeError('QQ 目标群号对应的群名称已变化，已停止')
    if len(matches) > 1:
        raise RuntimeError('QQ 搜索结果中没有唯一匹配的预设群，已停止')
    return matches[0] if matches else None


def search_results(data, target, identifier=None):
    """OCR fallback for group rows with member counts. Bare numbers can be search shortcuts."""
    name_matches = []
    bounds = _region(data, 'results')
    for line in data.get('lines',[]):
        words = [w for w in line.get('words',[]) if _in_region(w, bounds)]
        words.sort(key=lambda w:w['x'])
        text = _plain(_line_text(words))
        # Search mixes contacts and groups. A group row includes its member
        # count ending in 人; a contact with the same name must never qualify.
        pattern = re.escape(_plain(target)) + r"[\(\[〔][1-9]\d*\+?人[\)\]〕]?"
        if words and re.fullmatch(pattern,text):
            name_matches.append({'x':words[0]['x'],'y':min(w['y'] for w in words),
                                 'width':max(w['x']+w['width'] for w in words)-words[0]['x'],
                                 'height':max(w['height'] for w in words),
                                 'identifier_match': False})
    return name_matches


def job_signature(job):
    value = {key:job.get(key) for key in ('id','target_channel','target_name','target_identifier','text')}
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def delivery_warning(data):
    text = _plain(data.get('text',''))
    return any(value in text for value in ('发送失败','重新发送','网络连接已断开','网络异常','连接中','当前处于离线'))


def _foreground(window):
    import win32gui
    if win32gui.GetForegroundWindow() != window.handle:
        raise RuntimeError("QQ 前台焦点已改变，执行端已停止输入")


def _send_keys(keys, window=None):
    from pywinauto.keyboard import send_keys
    if window is not None:
        _foreground(window)
    send_keys(keys)


def _search_edit(window):
    """Return QQ's actual search Edit control when UIA exposes it."""
    if not hasattr(window, 'descendants'):
        return None
    bounds = window.rectangle()
    candidates = []
    for item in window.descendants():
        try:
            rect = item.rectangle()
            relative_left = rect.left - bounds.left
            relative_top = rect.top - bounds.top
            if (item.element_info.control_type == 'Edit'
                    and 0 <= relative_left < bounds.width() * .33
                    and 0 <= relative_top < bounds.height() * .18
                    and rect.width() > 20 and rect.height() > 10):
                candidates.append((item, rect))
        except Exception:
            continue
    if len(candidates) != 1:
        return None
    return candidates[0][0]


def _click_search_edit(window):
    """Focus QQ's actual search Edit control when UIA exposes it."""
    item = _search_edit(window)
    if item is None:
        return False
    bounds = window.rectangle()
    rect = item.rectangle()
    _foreground(window)
    window.click_input(coords=(rect.left - bounds.left + rect.width() // 2,
                               rect.top - bounds.top + rect.height() // 2))
    return True


class QQDesktopSender:
    """OCR-scoped QQ NT driver used by sender-agent.

    Every click is derived from the current foreground QQ screenshot and the
    target name. The driver refuses ambiguous search results and reports an
    unknown outcome after the send boundary when QQ cannot confirm the bubble.
    """

    def __init__(self, config=None, output_dir="data/sender", *, before_send=None):
        self.config = config or {}
        self.output_dir = output_dir
        self.before_send = before_send

    def _snapshot(self):
        return capture_ocr(self.output_dir, self.config)

    def _window(self):
        window = qq_window(self.config)
        window.set_focus()
        width, height = window.rectangle().width(), window.rectangle().height()
        reference = self.config.get('reference_size', [1200, 800])
        if (not isinstance(reference, (tuple, list)) or len(reference) != 2
                or any(type(value) not in (int, float) or value <= 0 for value in reference)):
            raise RuntimeError('QQ 窗口参考尺寸校准无效，已停止')
        if width < 600 or height < 400 or abs((width/height)/(reference[0]/reference[1])-1) > .05:
            raise RuntimeError('QQ 当前窗口比例与校准不匹配，请校准 reference_size 和 layout 后重试')
        return window

    def _calibrated_point(self, window, key, default=None):
        point = self.config.get(key, default)
        if (not isinstance(point, (list, tuple)) or len(point) != 2
                or any(type(value) not in (int, float) or not 0 < value < 1 for value in point)):
            raise RuntimeError(f'QQ {key} 点击位置尚未校准，已停止')
        return tuple(int(value*size) for value, size in zip(point, (window.rectangle().width(), window.rectangle().height())))

    def _target_bound(self, name, identifier):
        bindings = self.config.get('bound_targets', [])
        return isinstance(bindings, list) and sum(
            isinstance(item, dict) and item.get('name') == name and item.get('identifier') == identifier
            for item in bindings) == 1

    def _verify_group_info(self, window, name, identifier):
        automation_id = self.config.get('group_info_id_automation_id')
        if not automation_id:
            return False
        # This explicit local selector must refer to the group-info ID field,
        # not a text search through message contents or the member list.
        fields = [item for item in window.descendants()
                  if item.element_info.automation_id == automation_id]
        return len(fields) == 1 and bool(re.fullmatch(
            r'(?:群号[:：]?)?' + re.escape(_plain(identifier)), _plain(fields[0].window_text())))

    def _wait_snapshot(self, predicate, timeout=None):
        deadline = time.monotonic() + float(timeout or self.config.get("ocr_wait", 8))
        latest = None
        while time.monotonic() < deadline:
            latest = self._snapshot()
            if predicate(latest):
                return latest
            time.sleep(float(self.config.get("ocr_poll", .5)))
        return latest

    def select_group(self, target_name, target_identifier=None):
        window = self._window()
        data = self._snapshot()
        search = [word for word in _words(data) if _plain(word.get('text')) == '搜索'
                  and _in_region(word, _region(data, 'search'))]
        if len(search) == 1:
            _click(window, search[0])
        elif not self.config.get("search_fallback", True):
            raise RuntimeError("QQ 搜索框无法由 OCR 唯一定位，已停止")
        else:
            # QQ's placeholder is intentionally faint and is often omitted by
            # Windows OCR. The bounded point is inside the visible search pill,
            # never in the results list or message pane.
            edit = _search_edit(window)
            if edit is not None:
                _foreground(window)
                try:
                    edit.set_edit_text("")
                except Exception:
                    _click_search_edit(window)
            else:
                _foreground(window)
                window.click_input(coords=self._calibrated_point(window, 'search_point', (186/1200, 82/800)))
        import pyperclip
        expected_query = target_identifier or target_name
        edit = _search_edit(window)
        if edit is not None:
            try:
                edit.set_edit_text(expected_query)
            except Exception:
                pyperclip.copy(expected_query)
                _send_keys("^v", window)
        else:
            pyperclip.copy(expected_query)
            _send_keys("^v", window)
        # QQ's embedded Chromium field can keep focus while clipboard
        # round-trips report a stale value. Confirm the rendered query from a
        # fresh OCR frame instead of failing on that timing race.
        time.sleep(.12)
        query_frame = self._snapshot()
        if not (_search_control_value(window, expected_query)
                or search_query_visible(query_frame, expected_query)):
            raise RuntimeError("QQ 搜索框未确认收到预设查询词，已停止")
        time.sleep(float(self.config.get("search_wait", 1)))
        item = _group_search_item(window, target_name, target_identifier)
        if item is not None:
            _foreground(window)
            item.click_input()
            data = self._wait_snapshot(lambda value: chat_header(value, target_name))
            if not chat_header(data or {}, target_name):
                raise RuntimeError("QQ 当前会话标题与预设群名称不匹配，已停止")
            return data
        data = self._snapshot()
        target = search_results(data, target_name, target_identifier)
        if len(target) != 1:
            raise RuntimeError("QQ 搜索结果中没有唯一匹配的预设群，已停止")
        identity_verified = not target_identifier
        if not identity_verified:
            scale = data.get('height', 800)/800
            left, _, right, _ = _region(data, 'results')
            row_bottom = target[0]['y']+65*scale
            for line in data.get('lines', []):
                words = [word for word in line.get('words', []) if _in_region(word, _region(data, 'results'))]
                row_text = _plain(_line_text(sorted(words, key=lambda word: word['x'])))
                if words and re.fullmatch(r'.+[\(\[〔][1-9]\d*\+?人[\)\]〕]?', row_text):
                    row_y = min(word['y'] for word in words)
                    if row_y > target[0]['y']:
                        row_bottom = min(row_bottom, row_y)
            id_lines = []
            for line in data.get('lines', []):
                row_words = [word for word in line.get('words', [])
                             if left <= word.get('x', 0) < right
                             and target[0]['y']+18*scale <= word.get('y', 0) < row_bottom]
                id_lines.append(_plain(_line_text(row_words)))
            identity_verified = any(re.fullmatch(r'(?:群号[:：]?)?' + re.escape(_plain(target_identifier)), text)
                                    for text in id_lines)
            identity_verified = identity_verified or self._target_bound(target_name, target_identifier)
            if not identity_verified and not self.config.get('group_info_id_automation_id'):
                raise RuntimeError('QQ 未显示完整目标群号且没有本机绑定，不能确认目标身份')
        _click(window, target[0])
        data = self._wait_snapshot(lambda value: chat_header(value, target_name))
        if not chat_header(data or {}, target_name):
            raise RuntimeError("QQ 当前会话标题与预设群名称不匹配，已停止")
        if not identity_verified and not self._verify_group_info(window, target_name, target_identifier):
            raise RuntimeError('QQ 群资料未确认完整目标群号，已停止')
        return data

    def _draft(self, window):
        import pyperclip
        _foreground(window)
        window.click_input(coords=self._calibrated_point(window, 'composer_point', (.5, .78)))
        sentinel = "__BINDING_EMPTY_DRAFT__"
        pyperclip.copy(sentinel)
        _send_keys("^a", window)
        _send_keys("^c", window)
        time.sleep(.08)
        value = pyperclip.paste()
        return "" if value == sentinel else value

    def verify(self, job):
        """Inspect an uncertain job without pasting or pressing the send key."""
        directory = Path(self.output_dir)
        try:
            record=json.loads((directory / f"job-{job['id']}-attempt.json").read_text(encoding='utf-8'))
            before=json.loads((directory / f"job-{job['id']}-before.json").read_text(encoding='utf-8'))
        except (OSError,ValueError):
            raise RuntimeError("缺少本次发送前的证据，不能自动核验；请人工核对任务") from None
        if (record.get('signature') != job_signature(job)
                or ('attempts' in record and record['attempts'] != job.get('attempts'))):
            raise RuntimeError("本次发送证据与任务不匹配，不能自动核验")
        window = self._window()
        data = self._snapshot()
        if not chat_header(data, job["target_name"]):
            raise RuntimeError("核验需要 QQ 当前已打开目标群；不会自动切换或发送")
        if self._draft(window).strip():
            raise RuntimeError("QQ 仍有未发送草稿，不能确认为已发送")
        previous = record.get('self_count')
        live = (_own_message_count(window, job['text']) if type(previous) is int and previous >= 0
                and type(record.get('attempts')) is int else None)
        own_echo = live is not None and live > previous
        if delivery_warning(data) or not (own_echo or new_message_visible(before,data,job['text'])):
            raise RuntimeError("未确认本次发送新增的完整消息回显，保持结果待核对")
        return {"verified": True, "method": "qq-uia-readonly" if own_echo else "qq-ocr-readonly"}

    def send(self, job):
        if job.get("target_channel") == "qq_channel":
            raise RuntimeError("QQ 频道/子频道 UI 导航尚未校准，任务未发送")
        target_name = str(job.get("target_name", "")).strip()
        target_identifier = str(job.get("target_identifier", "")).strip()
        text = str(job.get("text", "")).strip()
        if not target_name or not text:
            raise RuntimeError("QQ 任务缺少目标群或消息正文")
        if job.get("poster_path"):
            raise RuntimeError("当前 QQ 执行端只支持文字消息，图片任务尚未发送")
        window = self._window()
        self.select_group(target_name, target_identifier)
        # QQ's composer is a large, stable bottom-right edit area. Before using
        # it, select/copy the current draft and refuse to overwrite user text.
        import pyperclip
        draft = self._draft(window)
        if draft.strip() and draft != text:
            raise RuntimeError("QQ 输入框已有未发送草稿，已停止避免覆盖")
        if draft != text:
            pyperclip.copy(text)
            _send_keys("^v", window)
        time.sleep(.25)
        before = self._snapshot()
        if self._draft(window) != text:
            raise RuntimeError("QQ 输入框未确认收到待发送文本，已停止")
        if not chat_header(before, target_name):
            raise RuntimeError("QQ 群标题在输入期间发生变化，已停止")
        if delivery_warning(before):
            raise RuntimeError("QQ 显示网络或发送异常，任务未发送")
        if self.before_send:
            self.before_send()
            # Lease renewal may take time. Recheck the visible conversation
            # and draft after it returns, before entering the send boundary.
            before = self._snapshot()
            if not chat_header(before, target_name) or delivery_warning(before) or self._draft(window) != text:
                raise RuntimeError('QQ 会话或草稿在发送确认期间发生变化，已停止')
        before_count = _own_message_count(window, text)

        def new_echo(snapshot):
            if not snapshot or not chat_header(snapshot, target_name):
                return False
            if before_count is not None:
                count = _own_message_count(window, text)
                if count is not None and count > before_count:
                    return True
            return new_message_visible(before, snapshot, text)

        directory = Path(self.output_dir)
        (directory / f"job-{job['id']}-before.json").write_text(json.dumps(before,ensure_ascii=False),encoding="utf-8")
        record = {'signature': job_signature(job), 'self_count': before_count, 'attempts': job.get('attempts')}
        (directory / f"job-{job['id']}-attempt.json").write_text(json.dumps(record), encoding='utf-8')
        send_word = [word for word in _words(before) if _plain(word.get('text')) == '发送'
                     and _in_region(word, _region(before, 'send'))]
        try:
            if len(send_word) == 1:
                _click(window, send_word[0])
            else:
                _send_keys("{ENTER}", window)
            self._wait_snapshot(new_echo, timeout=self.config.get("send_wait",6))
            # Give QQ a chance to surface a send failure after creating a local
            # bubble. This is client acceptance, not a recipient read receipt.
            time.sleep(float(self.config.get('confirm_delay',1.5)))
            latest = self._snapshot()
            if not new_echo(latest) or delivery_warning(latest) or self._draft(window).strip():
                raise QQDeliveryUnknown("QQ 已触发发送，但未确认新的完整消息回显及空白输入框")
            (directory / f"job-{job['id']}-after.json").write_text(json.dumps(latest,ensure_ascii=False),encoding="utf-8")
        except Exception as error:
            raise QQDeliveryUnknown("QQ 可能已发送，请核对群消息；执行端不会自动重发") from error
        return {"verified": True, "method": "qq-ocr-new-message" if new_message_visible(before, latest, text)
                else "qq-uia-self-message"}


async def recognize_image(path):
    from winrt.windows.storage import StorageFile, FileAccessMode
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    file = await StorageFile.get_file_from_path_async(str(Path(path).resolve()))
    stream = await file.open_async(FileAccessMode.READ)
    bitmap = None
    try:
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError("Windows 缺少可用的 OCR 语言包")
        result = await engine.recognize_async(bitmap)
        return {"text": result.text, "language": engine.recognizer_language.language_tag,
                "lines": [{"text": line.text, "words": [
                    {"text": word.text, "x": word.bounding_rect.x, "y": word.bounding_rect.y,
                     "width": word.bounding_rect.width, "height": word.bounding_rect.height}
                    for word in line.words]} for line in result.lines]}
    finally:
        if bitmap:
            bitmap.close()
        stream.close()


def prepare_accessibility(config=None):
    """Restart only the verified QQ executable with Chromium accessibility on."""
    import win32api
    import win32con
    import win32process
    window = qq_window(config)
    pid = window.element_info.process_id
    handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
    try:
        executable = Path(win32process.GetModuleFileNameEx(handle, 0)).resolve()
    finally:
        handle.Close()
    if executable.name.lower() != "qq.exe" or not executable.is_file():
        raise RuntimeError("QQ 窗口所属程序不符合预期，已停止准备")
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.Popen([str(executable), "--force-renderer-accessibility"], cwd=str(executable.parent))
    deadline = time.monotonic() + 25
    last = None
    while time.monotonic() < deadline:
        try:
            last = diagnose(config)
            if last["control_count"] > 10:
                return last
        except RuntimeError:
            pass
        time.sleep(1)
    if last:
        return last
    raise RuntimeError("QQ 已重开，请登录后重新运行 QQ 诊断")
