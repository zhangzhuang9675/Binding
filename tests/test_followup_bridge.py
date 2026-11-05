import copy
import sys
import threading
import types
import unittest
from unittest.mock import patch

from integrations import cas_followup_bridge as bridge


def item(fid, name, folder=False):
    return {'fid': fid, 'file_name': name, 'dir': folder, 'size': 42,
            'share_fid_token': 'must-never-leak'}


class Reply:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class Quark:
    BASE_URL = 'https://drive-pc.quark.cn'

    def __init__(self, tree=None):
        self.tree = tree or {'root': []}
        self.calls = []
        self.token = {'status': 200, 'code': 0, 'data': {'stoken': 'SECRET'}}

    def get_fids(self, paths):
        return [{'fid': 'root', 'file_path': paths[0]}]

    def extract_url(self, url):
        return 'share', 'SECRET', 'root', []

    def get_stoken(self, *args):
        return self.token

    def _send_request(self, method, url, params=None, **kwargs):
        self.calls.append((url, dict(params)))
        files = self.tree[str(params['pdir_fid'])]
        if isinstance(files, Exception):
            raise files
        page, size = int(params['_page']), int(params['_size'])
        return Reply({'code': 0, 'data': {'list': files[(page-1)*size:page*size]},
                      'metadata': {'_total': len(files)}})


def environment(adapter=None):
    adapter = adapter or Quark()
    config = {'accounts': [{'name': 'exact', 'drive_type': 'quark', 'cookie': 'SECRET'}],
              'tasklist': [], 'unrelated': {'private': 'SECRET'}}
    return {'config_data': config, 'get_account_by_name': lambda name: (adapter, 'quark'),
            '_config_lock': threading.Lock(), '_reload_config_data': lambda: config,
            '_save_config_to_db': lambda cfg: True, 'is_login': lambda: True}


class Reads(unittest.TestCase):
    def test_exact_account_resolution_holds_configuration_lock(self):
        env = environment()
        adapter = Quark()
        def resolve(name):
            self.assertTrue(env['_config_lock'].locked())
            return adapter, 'quark'
        env['get_account_by_name'] = resolve
        self.assertEqual(bridge.snapshot_response(env, 'exact', '/shows')[1], 200)

    def test_baidu_full_pages_nested_source_and_explicit_errors(self):
        def row(path, folder=False):
            return {'path': path, 'server_filename': path.rsplit('/', 1)[-1],
                    'isdir': int(folder), 'size': 9, 'private_token': 'SECRET'}
        tree = {'/shows': [row('/shows/a.mkv'), row('/shows/S1', True)],
                '/shows/S1': [row('/shows/S1/b.mkv')],
                '/shared': [row('/shared/Outer', True)],
                '/shared/Outer': [row('/shared/Outer/E01.mkv'), row('/shared/Outer/E02.mkv')]}
        calls = []
        def page(path, number, size):
            calls.append((path, number))
            return {'errno': 0, 'list': tree[path][(number-1)*size:number*size]}
        adapter = types.SimpleNamespace(
            _request=lambda method, url, params: Reply(page(params['dir'], int(params['page']), int(params['num']))),
            extract_url=lambda url: ('1id', 'SECRET', '/', []),
            _api_access_shared=lambda *args: {'errno': 0},
            _api_shared_paths=lambda url: {'uk': 123, 'shareid': 456, 'file_list': tree['/shared']},
            _api_list_shared_paths=lambda path, uk, sid, page, size: globals_page(path, page, size))
        globals_page = page
        env = environment()
        env['config_data']['accounts'][0]['drive_type'] = 'baidu'
        env['get_account_by_name'] = lambda name: (adapter, 'baidu')
        with patch.object(bridge, 'PAGE_SIZE', 1):
            data = bridge.snapshot_response(env, 'exact', '/shows')[0]['data']
            self.assertTrue(data['complete'])
            self.assertEqual({f['path'] for f in data['files']}, {'/shows/a.mkv', '/shows/S1/b.mkv'})
            data = bridge.source_response(env, 'exact', 'https://pan.baidu.com/s/1id')[0]['data']
            self.assertTrue(data['complete'])
            self.assertEqual({f['path'] for f in data['files']}, {'E01.mkv', 'E02.mkv'})
        self.assertIn(('/shows', 3), calls)  # terminal empty page required without total
        for code, expected in [(-6, 'unavailable'), (-65, 'unavailable'), (4, 'unavailable'), (105, 'invalid')]:
            adapter._api_access_shared = lambda *args, code=code: {'errno': code}
            self.assertEqual(bridge.source_response(env, 'exact', 'https://pan.baidu.com/s/1id')[0]['data']['state'], expected)
        adapter._api_access_shared = lambda *args: (_ for _ in ()).throw(TimeoutError('SECRET'))
        self.assertEqual(bridge.source_response(env, 'exact', 'https://pan.baidu.com/s/1id')[0]['data']['state'], 'unavailable')

    def test_request_and_depth_limits_never_claim_complete(self):
        adapter = Quark({'root': [item('sub', 'S1', True)], 'sub': [item('a', 'a.mkv')]})
        for constant in ('MAX_REQUESTS', 'MAX_DEPTH'):
            with patch.object(bridge, constant, 0):
                self.assertFalse(bridge.snapshot_response(environment(adapter), 'exact', '/shows')[0]['data']['complete'])
        adapter.tree = {'root': [item('a', 'a.mkv'), item('a', 'duplicate.mkv')]}
        self.assertFalse(bridge.snapshot_response(environment(adapter), 'exact', '/shows')[0]['data']['complete'])

    def test_exact_account_before_fallback(self):
        env = environment()
        env['get_account_by_name'] = lambda name: self.fail('resolver called')
        for name in ('', 'auto', 'missing'):
            self.assertFalse(bridge.snapshot_response(env, name, '/shows')[0]['success'])
        env['config_data']['accounts'] *= 2
        self.assertEqual(bridge.snapshot_response(env, 'exact', '/shows')[1], 409)

    def test_recursive_full_pagination_and_safe_fields(self):
        adapter = Quark({'root': [item('folder', 'S1', True), item('a', 'a.mkv')],
                         'folder': [item('b', 'b.mkv'), item('c', 'c.mkv')]})
        with patch.object(bridge, 'PAGE_SIZE', 1):
            payload, status = bridge.snapshot_response(environment(adapter), 'exact', '/shows')
        self.assertEqual(status, 200)
        self.assertTrue(payload['data']['complete'])
        self.assertEqual({f['path'] for f in payload['data']['files']},
                         {'/shows/a.mkv', '/shows/S1/b.mkv', '/shows/S1/c.mkv'})
        self.assertTrue(all(set(f) == {'fid', 'name', 'path', 'size'} for f in payload['data']['files']))
        self.assertNotIn('SECRET', str(payload))

    def test_limits_and_duplicate_cycles_are_incomplete(self):
        adapter = Quark({'root': [item('a', 'a.mkv'), item('b', 'b.mkv')]})
        with patch.object(bridge, 'MAX_ITEMS', 1):
            data = bridge.snapshot_response(environment(adapter), 'exact', '/shows')[0]['data']
        self.assertFalse(data['complete'])
        self.assertLessEqual(len(data['files']), 1)
        adapter.tree = {'root': [item('root', 'cycle', True)]}
        self.assertFalse(bridge.snapshot_response(environment(adapter), 'exact', '/shows')[0]['data']['complete'])

    def test_source_unwraps_only_outer_folder(self):
        adapter = Quark({'root': [item('outer', 'Show', True)],
                         'outer': [item('a', 'E01.mkv'), item('sub', 'Extras', True)],
                         'sub': [item('b', 'E02.mkv')]})
        data = bridge.source_response(environment(adapter), 'exact', 'https://pan.quark.cn/s/id')[0]['data']
        self.assertEqual(data['state'], 'available')
        self.assertTrue(data['complete'])
        self.assertEqual({f['path'] for f in data['files']}, {'E01.mkv', 'Extras/E02.mkv'})
        self.assertNotIn('SECRET', str(data))

    def test_source_invalid_only_explicit_evidence(self):
        adapter = Quark()
        for response, state in [({'status': 400, 'code': 41001, 'message': '分享已取消'}, 'invalid'),
                                ({'status': 401, 'code': 1, 'message': '登录失效'}, 'unavailable'),
                                ({'status': 500, 'code': 1, 'message': 'request error SECRET'}, 'unavailable')]:
            adapter.token = response
            payload, _ = bridge.source_response(environment(adapter), 'exact', 'https://pan.quark.cn/s/id')
            self.assertEqual(payload['data']['state'], state)
            self.assertNotIn('SECRET', str(payload))
        adapter.token = {'status': 200, 'data': {'stoken': 'SECRET'}}
        adapter.tree['root'] = TimeoutError('SECRET')
        self.assertEqual(bridge.source_response(environment(adapter), 'exact', 'https://pan.quark.cn/s/id')[0]['data']['state'], 'unavailable')

    def test_wrong_drive_and_invalid_paths_never_read(self):
        adapter = Quark()
        for path in ('relative', '/a/../b', '/a\x00'):
            self.assertEqual(bridge.snapshot_response(environment(adapter), 'exact', path)[1], 400)
        self.assertEqual(bridge.source_response(environment(adapter), 'exact', 'https://pan.baidu.com/s/id')[0]['data']['state'], 'unavailable')
        self.assertEqual(adapter.calls, [])


class Mutations(unittest.TestCase):
    def setUp(self):
        self.env = environment()
        self.task = {'taskname': 'show', 'account_name': 'exact', 'savepath': '/shows',
                     'shareurl': 'https://pan.quark.cn/s/old', 'pattern': '', 'shareurl_ban': 'old',
                     'extra': {'sort': 1}}
        self.current = copy.deepcopy(self.env['config_data'])
        self.current['tasklist'] = [copy.deepcopy(self.task), {'unrelated': True}]
        self.env['_reload_config_data'] = lambda: self.current
        self.saved = []
        self.env['_save_config_to_db'] = lambda cfg: self.saved.append(copy.deepcopy(cfg)) or True

    def mutate(self, action='remove', **extra):
        return bridge.task_response(self.env, {'expected': copy.deepcopy(self.task), 'action': action, **extra})

    def test_reload_exact_match_and_preserve_config(self):
        self.env['config_data']['tasklist'] = []  # stale globals must not win
        payload, code = self.mutate()
        self.assertEqual(code, 200)
        self.assertEqual(payload['data']['action'], 'remove')
        self.assertEqual(self.saved[0]['tasklist'], [{'unrelated': True}])
        self.assertEqual(self.saved[0]['unrelated'], self.current['unrelated'])
        self.assertNotIn('SECRET', str(payload))

    def test_stale_or_duplicate_full_dict_conflicts(self):
        self.current['tasklist'][0]['extra']['sort'] = 2
        self.assertEqual(self.mutate()[1], 409)
        self.current['tasklist'] = [copy.deepcopy(self.task), copy.deepcopy(self.task)]
        self.assertEqual(self.mutate()[1], 409)
        self.assertEqual(self.saved, [])

    def test_full_dict_type_equality_and_config_lock(self):
        self.current['tasklist'][0]['extra']['sort'] = True
        self.assertEqual(self.mutate()[1], 409)  # Python dict equality alone treats True == 1
        self.current['tasklist'][0] = copy.deepcopy(self.task)
        def reload_locked():
            self.assertTrue(self.env['_config_lock'].locked())
            return self.current
        def save_locked(cfg):
            self.assertTrue(self.env['_config_lock'].locked())
            return True
        self.env['_reload_config_data'] = reload_locked
        self.env['_save_config_to_db'] = save_locked
        self.assertEqual(self.mutate()[1], 200)

    def test_malformed_mutations_and_save_exception_are_safe(self):
        for payload in (None, [], {}, {'expected': {}, 'action': 'remove'},
                        {'expected': self.task, 'action': 'add'}):
            self.assertEqual(bridge.task_response(self.env, payload)[1], 400)
        self.env['_save_config_to_db'] = lambda cfg: (_ for _ in ()).throw(RuntimeError('SECRET'))
        payload, status = self.mutate()
        self.assertEqual(status, 502)
        self.assertNotIn('SECRET', str(payload))
        self.assertEqual(self.current['tasklist'][0], self.task)

    def test_replacement_only_allowed_fields(self):
        replacement = {'shareurl': 'https://pan.quark.cn/s/new', 'pattern': 'E02'}
        self.assertEqual(self.mutate('replace', replacement=replacement)[1], 200)
        result = self.saved[0]['tasklist'][0]
        expected = {**self.task, **replacement}
        expected.pop('shareurl_ban')
        self.assertEqual(result, expected)
        for bad in ({**replacement, 'savepath': '/else'}, {**replacement, 'shareurl': 'https://pan.baidu.com/s/new'}):
            self.assertEqual(self.mutate('replace', replacement=bad)[1], 400)
        restricted = {**replacement, 'update_subdir': '(?!)'}
        self.assertEqual(self.mutate('replace', replacement=restricted)[1], 200)
        self.assertEqual(self.saved[-1]['tasklist'][0]['update_subdir'], '(?!)')
        for unsafe in ('.*', '', None):
            self.assertEqual(self.mutate('replace', replacement={**replacement, 'update_subdir': unsafe})[1], 400)

    def test_refuses_unsafe_modes_running_and_failed_save(self):
        for field, value in [('replace', 'rename'), ('update_subdir_resave_mode', True)]:
            self.task[field] = value
            self.current['tasklist'][0] = copy.deepcopy(self.task)
            self.assertEqual(self.mutate('replace', replacement={'shareurl': 'https://pan.quark.cn/s/new', 'pattern': 'E02'})[1], 409)
            del self.task[field]
        self.current['tasklist'][0] = copy.deepcopy(self.task)
        self.env['_run_procs'] = {'manual': {'process': types.SimpleNamespace(poll=lambda: None)}}
        self.env['_run_procs_lock'] = threading.Lock()
        self.assertEqual(self.mutate()[1], 409)
        self.env['_run_procs'] = {}
        self.env['_save_config_to_db'] = lambda cfg: False
        before = copy.deepcopy(self.current)
        self.assertEqual(self.mutate()[1], 502)
        self.assertEqual(self.current, before)


class Routes(unittest.TestCase):
    def test_all_routes_authenticate_before_remote_reads_or_mutations(self):
        app = types.SimpleNamespace(routes={})
        app.add_url_rule = lambda path, name, fn, methods: app.routes.update({path: fn})
        request = types.SimpleNamespace(args={}, get_json=lambda silent=True: {})
        env = environment()
        env['is_login'] = lambda: False
        with patch.dict(sys.modules, {'flask': types.SimpleNamespace(jsonify=lambda p: p, request=request)}):
            bridge.register_routes(app, env)
            self.assertEqual(len(app.routes), 3)
            for fn in app.routes.values():
                self.assertEqual(fn()[1], 401)


class ExecutionGuard(unittest.TestCase):
    def setUp(self):
        self.env = environment()
        self.task = {'taskname': 'show', 'shareurl': 'https://pan.quark.cn/s/id'}
        self.env['config_data']['tasklist'] = [self.task]
        self.app = types.SimpleNamespace(view_functions={}, add_url_rule=lambda *a, **kw: None)
        self.flask = types.SimpleNamespace(jsonify=lambda p: p, request=types.SimpleNamespace())

    def register(self):
        with patch.dict(sys.modules, {'flask': self.flask}):
            bridge.register_routes(self.app, self.env)

    def mutate(self):
        return bridge.task_response(self.env, {'expected': self.task, 'action': 'remove'})

    def test_scheduler_export_registration_window_is_guarded(self):
        def original(*args):
            self.assertEqual(self.mutate()[1], 409)  # no process yet: export -> Popen window
            return 'done'
        job = types.SimpleNamespace(id='main', func=original)
        def modify_job(job_id, **changes):
            self.assertEqual(job_id, 'main')
            job.func = changes['func']
        self.env.update(run_python=original, scheduler=types.SimpleNamespace(
            get_jobs=lambda: [job], modify_job=modify_job))
        self.register()
        self.assertIs(job.func, self.env['run_python'])
        self.assertEqual(job.func('script', 'config'), 'done')
        self.assertEqual(self.mutate()[1], 200)

    def test_manual_stream_holds_lock_until_close_even_without_iteration(self):
        events = []
        class Stream:
            def __iter__(self):
                return self
            def __next__(self):
                events.append('next')
                return b'data'
            def close(self):
                events.append('close')
        def view():
            self.assertEqual(self.mutate()[1], 409)  # before Response exists
            return types.SimpleNamespace(is_streamed=True, response=Stream())
        self.app.view_functions['run_script_now'] = view
        self.register()
        response = self.app.view_functions['run_script_now']()
        self.assertEqual(self.mutate()[1], 409)
        self.assertEqual(self.app.view_functions['run_script_now']()[1], 409)
        closing = threading.Thread(target=response.response.close)
        closing.start()
        closing.join(timeout=2)
        self.assertFalse(closing.is_alive())
        response.response.close()  # idempotent; lock released from another thread
        self.assertEqual(events, ['close'])
        self.assertEqual(self.mutate()[1], 200)

    def test_manual_stream_exhaustion_and_nonstream_errors_release(self):
        for kind in ('nonstream', 'exception', 'stream'):
            with self.subTest(kind=kind):
                env = environment()
                def view():
                    if kind == 'exception':
                        raise RuntimeError('view failed')
                    return types.SimpleNamespace(is_streamed=kind == 'stream', response=iter([b'data']))
                app = types.SimpleNamespace(view_functions={'run_script_now': view}, add_url_rule=lambda *a, **kw: None)
                with patch.dict(sys.modules, {'flask': self.flask}):
                    bridge.register_routes(app, env)
                if kind == 'exception':
                    with self.assertRaises(RuntimeError):
                        app.view_functions['run_script_now']()
                else:
                    response = app.view_functions['run_script_now']()
                    if kind == 'stream':
                        self.assertEqual(list(response.response), [b'data'])
                lock = env['_binding_followup_execution_lock']
                self.assertTrue(lock.acquire(blocking=False))
                lock.release()

    def test_mutation_holds_execution_guard_through_reload_and_save(self):
        self.register()
        lock = self.env['_binding_followup_execution_lock']
        def reload_config():
            self.assertTrue(lock.locked())
            self.assertTrue(self.env['_config_lock'].locked())
            return self.env['config_data']
        self.env['_reload_config_data'] = reload_config
        self.env['_save_config_to_db'] = lambda cfg: lock.locked()
        self.assertEqual(self.mutate()[1], 200)
        self.assertFalse(lock.locked())


if __name__ == '__main__':
    unittest.main()
