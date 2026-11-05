"""Exercise the actual bundled image through its only public port (CI fixture data)."""
import http.cookiejar
import json
import sys
import time
from urllib.error import URLError
from urllib.request import HTTPCookieProcessor, Request, build_opener


def main():
    origin = 'http://localhost:18679'
    opener = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
    csrf = ''

    def request(path, payload=None):
        headers = {'Origin': origin, 'Content-Type': 'application/json', 'X-CSRF-Token': csrf}
        body = None if payload is None else json.dumps(payload).encode()
        with opener.open(Request(origin + path, data=body, headers=headers), timeout=10) as response:
            return response.read()

    for _ in range(60):
        try:
            session = json.loads(request('/api/session'))
            break
        except (OSError, URLError):
            time.sleep(1)
    else:
        raise AssertionError('bundled server did not start')
    if '--restart' in sys.argv:
        assert session['needs_setup'] is False
        csrf = json.loads(request('/api/login', {'password': 'ci-fixture-password'}))['csrf']
        assert json.loads(request('/api/state'))['engine']['bundled'] is True
        config = json.loads(request('/transfer/data'))['data']
        assert len(config['accounts']) == 1 and config['accounts'][0]['enabled'] is False
        records = json.loads(request('/api/resources'))
        assert records['total'] == 1
        assert records['items'][0]['analysis']['recommendation'] == 'watch'
        assert json.loads(request('/api/followups/tasks')) == {'supported': True, 'tasks': []}
        assert json.loads(request('/api/followups'))['active'] == []
        print('Restart retained Binding login, engine configuration and discovered progress evidence')
        return
    assert session['needs_setup'] is True
    assert b'<div id="root">' in request('/')
    csrf = json.loads(request('/api/setup', {'password': 'ci-fixture-password'}))['csrf']
    state = json.loads(request('/api/state'))
    assert state['engine']['bundled'] is True
    assert state['engine']['version'] == 'v0.8.18'
    assert state['remote']['accounts'] == []
    page = request('/transfer/')
    assert b'/transfer/' in page and b'XMLHttpRequest' in page
    config = json.loads(request('/transfer/data'))
    assert config['success'] is True
    assert 'api_token' not in config['data']
    assert config['data']['accounts'] == []
    assert config['data']['tasklist'] == []
    assert json.loads(request('/api/followups/tasks')) == {'supported': True, 'tasks': []}
    assert json.loads(request('/api/followups'))['completed'] == []
    assert b'Vue' in request('/transfer/static/js/vue@2.js')
    # A fictional disabled account proves that the engine persists configuration
    # and Binding discovers it; it never causes a request to a real cloud drive.
    saved = json.loads(request('/transfer/update', {'accounts': [{'name': 'CI disabled fixture', 'drive_type': 'quark', 'cookie': '', 'enabled': False}], 'tasklist': []}))
    assert saved['success'] is True
    for _ in range(30):
        state = json.loads(request('/api/state'))
        if state['remote']['accounts']:
            break
        time.sleep(.2)
    assert state['remote']['accounts'][0]['account'] == 'CI disabled fixture'
    assert state['remote']['accounts'][0]['enabled'] is False
    assert len(json.loads(request('/transfer/data'))['data']['accounts']) == 1
    resource = json.loads(request('/api/resources', {'title': 'CI resource fixture', 'year': 2026,
        'description': '连载中 共24集 更新至8集', 'quark_url': 'https://pan.quark.cn/s/ci-fixture',
        'quark_folder': 'CI-original-folder'}))
    assert resource['analysis']['recommendation'] == 'watch'
    assert resource['analysis']['latest_episode'] == 8
    assert resource['analysis']['completion_verified'] is False
    assert json.loads(request('/api/resources/plan', {'id': resource['id']}))['submitted'] is False
    print('Actual bundled engine, authenticated proxy, assets and config persistence passed')


if __name__ == '__main__':
    main()
