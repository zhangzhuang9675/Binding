"""Local HTTP fixture matching v0.8.18 native envelopes, with fictional accounts only."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


def create_fake_cas(port=0):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlsplit(self.path)
            query = parse_qs(parsed.query)
            if query.get('token') != ['fixture-token']:
                return self.reply(200, {'success': False, 'message': 'PRIVATE-COOKIE'})
            if parsed.path == '/data':
                return self.reply(200, {'success': True, 'data': {
                    'accounts': [{'name': '百度演示账号', 'drive_type': 'baidu', 'enabled': True, 'cookie': 'PRIVATE-COOKIE'},
                                 {'name': '夸克演示账号', 'drive_type': 'quark', 'enabled': True, 'cookie': 'PRIVATE-COOKIE'},
                                 {'name': '备用账号', 'drive_type': 'quark', 'enabled': False}],
                    'tasklist': [{'taskname': '示例连载更新', 'account_name': '夸克演示账号', 'savepath': '/影视/示-例-剧', 'shareurl': 'PRIVATE-SOURCE'}],
                    'api_token': 'fixture-token'}})
            if parsed.path == '/get_savepath_detail':
                account = query.get('account_name', [''])[0]
                drive = 'baidu' if account == '百度演示账号' else 'quark'
                fid = query.get('fid', [''])[0]
                tree = {'0': [('tv', '影视'), ('docs', '资料')], 'tv': [('show', '示-例-剧（先转存在看，避免数据丢失）')], 'show': [('season', '第一季')]}
                rows = [{'fid': identifier, 'file_name': name, 'dir': True, 'file_type': 0} for identifier, name in tree.get(fid, [])]
                rows.append({'fid': 'file', 'file_name': '介绍.txt', 'dir': False, 'file_type': 1})
                return self.reply(200, {'success': True, 'data': {'list': rows, 'paths': [], 'drive_type': drive}})
            return self.reply(404, {})

        def reply(self, code, data):
            raw = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread
