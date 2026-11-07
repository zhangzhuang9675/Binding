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
    if len(windows) != 1:
        raise RuntimeError(f"需要唯一的已登录 QQ 主窗口，当前找到 {len(windows)} 个")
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
    window.capture_as_image().save(directory / "qq-current.png")
    data = asyncio.run(recognize_image(directory / "qq-current.png"))
    data.update(width=window.rectangle().width(), height=window.rectangle().height())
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


def chat_header(data, target):
    width, height = data.get("width", 1200), data.get("height", 800)
    matches = []
    for line in data.get("lines", []):
        words = [w for w in line.get("words", [])
                 if width * .32 <= w.get("x", 0) < width * .75
                 and height * .065 <= w.get("y", 0) < height * .14]
        if words:
            matches.append(_plain(_line_text(sorted(words, key=lambda w: w["x"]))))
    return sum(bool(re.fullmatch(re.escape(_plain(target)) + r"\([1-9]\d*\)", value)) for value in matches) == 1


def region_text(data, region):
    width, height = data.get("width", 1200), data.get("height", 800)
    top, bottom = {"messages": (.145, .665), "composer": (.73, .90)}[region]
    lines = []
    for line in data.get("lines", []):
        words = [word for word in line.get("words", [])
                 if width * .32 <= word.get("x", 0) < width * .80
                 and height * top <= word.get("y", 0) < height * bottom]
        if words:
            lines.append((min(word["y"] for word in words), _line_text(sorted(words, key=lambda w: w["x"]))))
    return "\n".join(text for _, text in sorted(lines))


def new_message_visible(before, after, text):
    wanted = _plain(text)
    if not wanted or not _plain(region_text(after, "composer")) == "":
        return False
    old_count = _plain(region_text(before, "messages")).count(wanted)
    new_count = _plain(region_text(after, "messages")).count(wanted)
    return new_count > old_count


def search_results(data, target):
    matches = []
    for line in data.get('lines',[]):
        words = [w for w in line.get('words',[]) if 125 <= w.get('x',0) < 370 and 125 <= w.get('y',0) < 730]
        words.sort(key=lambda w:w['x'])
        text = _plain(_line_text(words))
        # Search mixes contacts and groups. A group row includes its member
        # count ending in 人; a contact with the same name must never qualify.
        pattern = re.escape(_plain(target)) + r"[\(\[〔]\d+人[\)\]〕]?"
        if words and re.fullmatch(pattern,text):
            matches.append({'x':words[0]['x'],'y':min(w['y'] for w in words),
                            'width':max(w['x']+w['width'] for w in words)-words[0]['x'],
                            'height':max(w['height'] for w in words)})
    return matches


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


class QQDesktopSender:
    """OCR-scoped QQ NT driver used by sender-agent.

    Every click is derived from the current foreground QQ screenshot and the
    target name. The driver refuses ambiguous search results and reports an
    unknown outcome after the send boundary when QQ cannot confirm the bubble.
    """

    def __init__(self, config=None, output_dir="data/sender"):
        self.config = config or {}
        self.output_dir = output_dir

    def _snapshot(self):
        return capture_ocr(self.output_dir, self.config)

    def _window(self):
        window = qq_window(self.config)
        window.set_focus()
        if (window.rectangle().width(), window.rectangle().height()) != (1200, 800):
            from pywinauto import Desktop
            Desktop(backend="win32").window(handle=window.handle).move_window(width=1200, height=800)
            time.sleep(.3)
        return window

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
        search = _word_matches(data, "搜索", max_y=130, max_x=390)
        if len(search) == 1:
            _click(window, search[0])
        elif not self.config.get("search_fallback", True):
            raise RuntimeError("QQ 搜索框无法由 OCR 唯一定位，已停止")
        else:
            # QQ's placeholder is intentionally faint and is often omitted by
            # Windows OCR. The bounded point is inside the visible search pill,
            # never in the results list or message pane.
            window.click_input(coords=(186, 82))
        _send_keys("^a", window)
        import pyperclip
        pyperclip.copy(target_identifier or target_name)
        _send_keys("^v", window)
        _send_keys("^a", window)
        pyperclip.copy('__BINDING_SEARCH_CHECK__')
        _send_keys("^c", window)
        time.sleep(.08)
        if pyperclip.paste() != (target_identifier or target_name):
            raise RuntimeError("QQ 搜索框未确认收到预设查询词，已停止")
        time.sleep(float(self.config.get("search_wait", 1)))
        data = self._snapshot()
        target = search_results(data, target_name)
        if len(target) != 1:
            raise RuntimeError("QQ 搜索结果中没有唯一匹配的预设群，已停止")
        if target_identifier and target_identifier != target_name:
            row_words=[w for w in _words(data) if 125 <= w['x'] < 370 and target[0]['y']+18 <= w['y'] <= target[0]['y']+65]
            if target_identifier not in [w.get('text','') for w in row_words]:
                raise RuntimeError("QQ 搜索结果未显示完整目标群号，不能确认目标身份")
        _click(window, target[0])
        data = self._wait_snapshot(lambda value: chat_header(value, target_name))
        if not chat_header(data or {}, target_name):
            raise RuntimeError("QQ 当前会话标题与预设群名称不匹配，已停止")
        return data

    def _draft(self, window):
        import pyperclip
        _foreground(window)
        window.click_input(coords=(600,624))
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
        if record.get('signature') != job_signature(job):
            raise RuntimeError("本次发送证据与任务不匹配，不能自动核验")
        window = self._window()
        data = self._snapshot()
        if not chat_header(data, job["target_name"]):
            raise RuntimeError("核验需要 QQ 当前已打开目标群；不会自动切换或发送")
        if self._draft(window).strip():
            raise RuntimeError("QQ 仍有未发送草稿，不能确认为已发送")
        if delivery_warning(data) or not new_message_visible(before,data,job['text']):
            raise RuntimeError("未确认本次发送新增的完整消息回显，保持结果待核对")
        return {"verified": True, "method": "qq-ocr-readonly"}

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
        directory = Path(self.output_dir)
        (directory / f"job-{job['id']}-before.json").write_text(json.dumps(before,ensure_ascii=False),encoding="utf-8")
        (directory / f"job-{job['id']}-attempt.json").write_text(json.dumps({'signature':job_signature(job)}),encoding='utf-8')
        send_word = _word_matches(before, "发送", min_y=700, min_x=700)
        try:
            if len(send_word) == 1:
                _click(window, send_word[0])
            else:
                _send_keys("{ENTER}", window)
            latest = self._wait_snapshot(lambda value: chat_header(value,target_name) and new_message_visible(before,value,text), timeout=self.config.get("send_wait",6))
            # Give QQ a chance to surface a send failure after creating a local
            # bubble. This is client acceptance, not a recipient read receipt.
            time.sleep(float(self.config.get('confirm_delay',1.5)))
            latest = self._snapshot()
            if latest is None or delivery_warning(latest) or not chat_header(latest,target_name) or not new_message_visible(before,latest,text) or self._draft(window).strip():
                raise QQDeliveryUnknown("QQ 已触发发送，但未确认新的完整消息回显及空白输入框")
            (directory / f"job-{job['id']}-after.json").write_text(json.dumps(latest,ensure_ascii=False),encoding="utf-8")
        except Exception as error:
            raise QQDeliveryUnknown("QQ 可能已发送，请核对群消息；执行端不会自动重发") from error
        return {"verified": True, "method": "qq-ocr-new-message"}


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
