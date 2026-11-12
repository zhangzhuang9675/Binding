"""Open Binding's dedicated, local-only Chrome session for manual XHS login.

This entry point has no queue client, does not copy browser credentials, and
does not type or send messages. Keep it running while the sender uses CDP.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import time
from http.client import HTTPConnection
from pathlib import Path


def _launch(profile, port):
    candidates = [Path(root)/'Google/Chrome/Application/chrome.exe' for root in
                  (os.getenv('PROGRAMFILES', ''), os.getenv('PROGRAMFILES(X86)', ''), os.getenv('LOCALAPPDATA', '')) if root]
    executable = next((str(path) for path in candidates if path.is_file()), None)
    executable = executable or shutil.which('google-chrome') or shutil.which('chromium')
    if not executable:
        raise ValueError('未找到已安装的 Chrome，请先安装官方 Chrome')
    # Native Chrome owns this dedicated profile. Playwright's launch API adds a
    # debugging pipe, which prevents exposing the intended reusable CDP port.
    child = subprocess.Popen([
        executable, f'--user-data-dir={profile}', f'--remote-debugging-port={port}',
        '--remote-debugging-address=127.0.0.1', '--no-first-run', '--no-default-browser-check',
        '--new-window', 'https://www.xiaohongshu.com/',
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        connection = HTTPConnection('127.0.0.1', port, timeout=1)
        try:
            connection.request('GET', '/json/version')
            response = connection.getresponse()
            info = json.loads(response.read(65536))
            if response.status == 200 and isinstance(info.get('Browser'), str):
                print(f'Binding 小红书专用浏览器已打开，CDP: http://127.0.0.1:{port}', flush=True)
                print('请在新窗口手动登录并打开目标群；此程序不会发送消息。', flush=True)
                return
        except (OSError, ValueError):
            pass
        finally:
            connection.close()
        time.sleep(0.2)
    raise ValueError('专用浏览器已尝试打开，但本机 CDP 端口未就绪；请检查浏览器窗口')


def open_browser(profile_dir, port=18781):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('浏览器调试端口必须为 1024–65535 的整数')
    with socket.socket() as probe:
        if os.name == 'nt' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(('127.0.0.1', port))
        except OSError:
            raise ValueError('浏览器调试端口已占用，请使用已启动的专用浏览器或选择其他端口') from None
    profile = Path(profile_dir).expanduser().resolve()
    # Never use the user's ordinary browser data directory as an automation profile.
    if profile.name != 'xhs-profile':
        raise ValueError('专用浏览器资料目录的末级名称必须为 xhs-profile')
    profile.mkdir(parents=True, exist_ok=True)
    _launch(profile, port)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Binding 小红书专用浏览器（仅本机调试，不发送消息）')
    parser.add_argument('--profile-dir', default='data/sender/xhs-profile')
    parser.add_argument('--port', type=int, default=18781)
    args = parser.parse_args(argv)
    try:
        open_browser(args.profile_dir, args.port)
        return 0
    except KeyboardInterrupt:
        return 0
    except ValueError as error:
        print(str(error))
        return 2
    except Exception:
        print('无法打开小红书专用浏览器，请检查 Chrome、Playwright、资料目录和网络。未发送消息。')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
