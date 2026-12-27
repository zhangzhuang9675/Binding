"""Native Binding configuration boundary; the vendored engine stays unchanged."""
import copy
from functools import wraps
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
import ntpath
import os
import re
from urllib.parse import urlsplit

KEEP_SECRET = '__BINDING_KEEP_SECRET__'
DRIVES = ('quark', '115', 'baidu', 'xunlei', 'aliyun', 'uc', '123pan', 'cloud189')
SHARE_HOSTS = {
    'pan.quark.cn', '115.com', 'www.115.com', 'pan.baidu.com',
    'pan.xunlei.com', 'alipan.com', 'www.alipan.com', 'drive.uc.cn',
    '123pan.com', 'www.123pan.com', '123pan.cn', 'www.123pan.cn',
    'cloud.189.cn',
}
PRIVATE = {'webui', 'api_token', 'cookie', 'task_plugins_config_default'}
SECRET = re.compile(r'cookie|password|token|secret|api_key|webhook|authorization', re.I)


def revision(config):
    return hashlib.sha256(json.dumps(config, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def cron_entries(value):
    """Return validated five-field cron rules using the engine's separators."""
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError('定时规则格式不正确')
    entries = [item.strip() for item in re.split(r'[;\r\n]+', value) if item.strip()]
    if not entries:
        return []
    from apscheduler.triggers.cron import CronTrigger
    for entry in entries:
        try:
            CronTrigger.from_crontab(entry)
        except (ValueError, TypeError):
            raise ValueError('定时规则应为有效的五段 Cron 表达式') from None
    return entries


def _valid_task_share(value):
    if (not isinstance(value, str) or len(value) > 8192
            or any(char.isspace() or ord(char) < 32 for char in value)):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == 'https' and parsed.hostname in SHARE_HOSTS
                and not parsed.username and not parsed.password
                and parsed.port is None
                and parsed.path not in ('', '/'))
    except ValueError:
        return False


def _valid_task_path(value):
    return (isinstance(value, str) and len(value) <= 2000 and value.startswith('/')
            and '\\' not in value and not any(ord(char) < 32 for char in value)
            and all(part not in ('.', '..') for part in value.split('/'))
            and (value == '/' or ('//' not in value and not value.endswith('/'))))


def masked(value, path=()):
    if isinstance(value, dict):
        return {key: masked(item, (*path, key)) for key, item in value.items()}
    if isinstance(value, list):
        return [masked(item, (*path, str(index))) for index, item in enumerate(value)]
    secret = bool(path and (SECRET.search(path[-1]) or (path[0] == 'push_config' and isinstance(value, str))))
    return KEEP_SECRET if secret and isinstance(value, str) and value else value


def restore(value, previous):
    if value == KEEP_SECRET:
        if not isinstance(previous, str) or not previous:
            raise ValueError('已保存凭据已变化，请刷新配置后重试')
        return previous
    if isinstance(value, dict):
        old = previous if isinstance(previous, dict) else {}
        return {key: restore(item, old.get(key)) for key, item in value.items() if not key.startswith('_binding_')}
    if isinstance(value, list):
        old = previous if isinstance(previous, list) else []
        return [restore(item, old[index] if index < len(old) else None) for index, item in enumerate(value)]
    return value


def public_state(env, config):
    visible = {key: value for key, value in config.items() if key not in PRIVATE}
    visible.setdefault('accounts', [])
    visible.setdefault('tasklist', [])
    visible = masked(visible)
    for index, account in enumerate(visible['accounts']):
        account['_binding_ref'] = str(index)
    for index, task in enumerate(visible['tasklist']):
        task['_binding_ref'] = f'task:{index}'
        task['_binding_task_key'] = revision(config['tasklist'][index])
    config_source = _config_source_notice(env)
    return {'config': visible, 'revision': revision(config),
            'config_source': config_source,
            'drive_types': list(DRIVES), 'plugin_flags': env.get('PLUGIN_FLAGS', ''),
            'task_plugins_config_default': copy.deepcopy(env.get('task_plugins_config_default', {})),
            'version': env.get('app').config.get('APP_VERSION', '') if env.get('app') else ''}


def _config_source_notice(env):
    """Describe which local file is authoritative without exposing its path."""
    configured = env.get('CONFIG_PATH') or os.environ.get('CONFIG_PATH', '')
    if configured:
        config_dir = os.path.dirname(os.path.realpath(configured))
    else:
        config_dir = ''
    database_present = bool(config_dir and os.path.isfile(os.path.join(config_dir, 'sync_records.db')))
    if database_present:
        return {
            'authority': 'sync_records.db',
            'fallback': 'quark_config.json',
            'message': '账号和转存任务以 sync_records.db 为准，quark_config.json 仅保留为旧版导出或兼容回退文件。',
        }
    return {
        'authority': 'quark_config.json',
        'fallback': '',
        'message': '当前未发现 sync_records.db，账号和转存任务读取 quark_config.json。',
    }


def merge_patch(current, patch):
    if not isinstance(patch, dict) or not patch or any(not isinstance(key, str) or key in PRIVATE or key.startswith('_binding_') for key in patch):
        raise ValueError('配置分区不正确')
    if 'sync_tasks' in patch:
        raise ValueError('本地同步任务请通过同步任务管理保存')
    updated = copy.deepcopy(current)
    rename = {}
    if 'accounts' in patch:
        incoming = patch['accounts']
        if not isinstance(incoming, list) or any(not isinstance(row, dict) for row in incoming):
            raise ValueError('网盘账号格式不正确')
        old = current.get('accounts', [])
        accounts, references, names = [], set(), set()
        for row in incoming:
            name = row.get('name', '')
            if not isinstance(name, str) or not name.strip() or name != name.strip() or name == 'auto' or name in names:
                raise ValueError('账号名称须唯一、非空，且不能使用 auto')
            if row.get('drive_type') not in DRIVES:
                raise ValueError('网盘类型不受支持')
            if type(row.get('enabled', True)) is not bool or type(row.get('default', False)) is not bool:
                raise ValueError('账号启用与默认状态格式不正确')
            names.add(name)
            ref = row.get('_binding_ref')
            previous = {}
            if ref is not None:
                if not isinstance(ref, str) or not ref.isdigit() or int(ref) >= len(old) or ref in references:
                    raise ValueError('账号引用已变化，请刷新后重试')
                references.add(ref)
                previous = old[int(ref)]
                rename[previous.get('name')] = name
            account = restore(row, previous)
            root_fid = account.get('sync_root_fid', '0')
            root_path = account.get('sync_root_path', '/')
            if (not isinstance(root_fid, str) or not root_fid or len(root_fid) > 500
                    or any(char in root_fid for char in ('\x00', '\r', '\n'))
                    or not isinstance(root_path, str) or not root_path.startswith('/') or len(root_path) > 2000
                    or any(part in ('.', '..') for part in root_path.split('/'))
                    or any(char in root_path for char in ('\x00', '\r', '\n'))
                    or (root_path != '/' and (root_path.endswith('/') or '//' in root_path))):
                raise ValueError('同步起始目录格式不正确')
            if previous.get('drive_type') in ('aliyun', 'xunlei') and previous.get('cookie'):
                if account.get('drive_type') != previous.get('drive_type') or account.get('cookie') != previous.get('cookie'):
                    raise ValueError('已有阿里或迅雷凭据请使用专门的更新令牌操作')
            accounts.append(account)
        if sum(bool(row.get('default')) for row in accounts) > 1:
            raise ValueError('只能设置一个默认账号')
        updated['accounts'] = accounts
    for key, value in patch.items():
        if key == 'tasklist':
            if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
                raise ValueError('转存任务格式不正确')
            # References are scoped to the revision-checked configuration snapshot.
            # The source row, never the incoming array position, owns its secrets.
            # Reusing a reference intentionally copies that source task's options.
            previous = {f'task:{index}': row for index, row in enumerate(current.get('tasklist', []))}
            tasks = []
            for row in value:
                ref = row.get('_binding_ref')
                if ref is not None and (not isinstance(ref, str) or ref not in previous):
                    raise ValueError('任务引用已变化，请刷新后重试')
                tasks.append(restore(row, previous.get(ref, {})))
            updated[key] = tasks
        elif key != 'accounts':
            updated[key] = restore(value, current.get(key))
    if 'accounts' in patch:
        names = {row['name'] for row in updated['accounts']}
        for task in updated.get('tasklist', []):
            account = task.get('account_name', '')
            if not isinstance(account, str):
                raise ValueError('任务账号引用格式不正确')
            if account in rename:
                task['account_name'] = rename[account]
            elif account not in ('', 'auto') and account not in names:
                raise ValueError('该账号仍有转存任务引用，请先调整任务账号再删除')
    if 'tasklist' in patch:
        tasks = updated['tasklist']
        if not isinstance(tasks, list) or any(not isinstance(task, dict) for task in tasks):
            raise ValueError('转存任务格式不正确')
        account_names = [row.get('name') for row in updated.get('accounts', []) if isinstance(row, dict)]
        for task in tasks:
            account = task.get('account_name', '')
            if not isinstance(account, str):
                raise ValueError('任务账号引用格式不正确')
            if account not in ('', 'auto') and account_names.count(account) != 1:
                raise ValueError('任务引用的网盘账号不存在或不唯一，请重新选择')
            if (any(not isinstance(task.get(key), str) or not task[key].strip() for key in ('taskname', 'shareurl', 'savepath'))
                    or not _valid_task_share(task['shareurl'])
                    or not _valid_task_path(task['savepath'])):
                raise ValueError('转存任务须填写名称、分享链接和保存目录')
            if not isinstance(task.get('runweek', list(range(1, 8))), list) or any(type(day) is not int or day not in range(1, 8) for day in task.get('runweek', [])):
                raise ValueError('运行星期必须为 1–7')
    if 'crontab' in patch:
        cron = updated['crontab']
        cron_entries(cron)
    for key in ('push_config', 'plugins', 'magic_regex', 'source'):
        if key in patch and not isinstance(updated[key], dict):
            raise ValueError('配置分区须为对象')
    return updated


def _validate_sync_browse_path(env, relative):
    """Require a relative path whose resolved target stays within DATAFILES_DIR."""
    if (not isinstance(relative, str) or '\x00' in relative
            or relative.startswith(('/', '\\')) or ntpath.splitdrive(relative)[0]):
        raise ValueError('只能浏览 datafiles 目录内的相对路径')
    root = os.path.realpath(env.get('DATAFILES_DIR', './datafiles'))
    target = os.path.realpath(os.path.join(root, relative.replace('\\', os.sep)))
    if os.path.commonpath((os.path.normcase(root), os.path.normcase(target))) != os.path.normcase(root):
        raise ValueError('只能浏览 datafiles 目录内的相对路径')


def _scheduler_state(env):
    scheduler = env.get('scheduler')
    unknown = {'status': 'unknown', 'next_run_at': None, 'running': None, 'jobs': []}
    if scheduler is None:
        return unknown
    try:
        status = {0: 'stopped', 1: 'running', 2: 'paused'}.get(scheduler.state)
        if status is None:
            return unknown
        # get_jobs holds APScheduler's own job-store lock. Never reconstruct
        # next_run_time from configuration or call the job's trigger.
        jobs = scheduler.get_jobs()
        visible = []
        for index, job in enumerate(jobs):
            kind = 'sync' if job.id.startswith('sync_') else 'transfer'
            next_run = getattr(job, 'next_run_time', None)
            if isinstance(next_run, datetime) and next_run.tzinfo is not None:
                next_run = next_run.astimezone(timezone.utc).isoformat(timespec='seconds')
            else:
                next_run = None
            executor = getattr(scheduler, '_executors', {}).get(getattr(job, 'executor', 'default'))
            running = None
            if executor is not None and hasattr(executor, '_instances'):
                with getattr(executor, '_lock', None) or nullcontext():
                    running = executor._instances.get(job.id, 0) > 0
            if kind == 'transfer' and isinstance(env.get('_run_procs'), dict):
                with env.get('_run_procs_lock') or nullcontext():
                    info = env['_run_procs'].get('__scheduler__')
                    process = info.get('process') if isinstance(info, dict) else None
                    if process is not None:
                        running = process.poll() is None
            # Job IDs, names and arguments may contain filesystem paths and
            # credentials. Only expose a generated reference and fixed type.
            visible.append({'id': f'{kind}:{index}', 'kind': kind,
                            'next_run_at': next_run, 'running': running})
        dates = [item['next_run_at'] for item in visible if item['next_run_at']]
        known = [item['running'] for item in visible if item['running'] is not None]
        running = True if any(known) else (False if len(known) == len(visible) else None)
        if status == 'running' and not running and dates:
            overdue = datetime.now(timezone.utc) - datetime.fromisoformat(min(dates))
            if overdue.total_seconds() > 90:
                status = 'stale'
        return {'status': status, 'next_run_at': min(dates) if dates else None,
                'running': running, 'jobs': visible}
    except Exception:
        return unknown


def operations_state(env, config=None):
    """Read live scheduler state and minimal task summaries without I/O writes."""
    config = config if isinstance(config, dict) else {}
    accounts = {row.get('name'): row for row in config.get('accounts', [])
                if isinstance(row, dict) and isinstance(row.get('name'), str)}
    cron = config.get('crontab', '')
    try:
        cron_rules = cron_entries(cron)
    except (ValueError, TypeError, ImportError):
        cron_rules = []
    tasks = []
    for index, task in enumerate(config.get('tasklist', [])):
        if not isinstance(task, dict):
            continue
        account = accounts.get(task.get('account_name'), {})
        runweek = task.get('runweek', list(range(1, 8)))
        tasks.append({'task_ref': f'task:{index}',
                      'title': task.get('taskname', '')[:200] if isinstance(task.get('taskname'), str) else '',
                      'drive': account.get('drive_type') if account.get('drive_type') in DRIVES else None,
                      'runweek': sorted({day for day in runweek if type(day) is int and 1 <= day <= 7}) if isinstance(runweek, list) else [],
                      'schedule': '\n'.join(cron_rules),
                      'work_key': None, 'verified_episodes': [], 'verified_at': None})
    followup = os.environ.get('BINDING_FOLLOWUP_BRIDGE') == '1'
    return {'status': 'online', 'scheduler': _scheduler_state(env),
            'capabilities': {'engine_drives': list(DRIVES), 'followup_management': followup,
                             'owned_shares': followup, 'existing_share_lookup': followup,
                             'permanent_share_files': followup},
            'week_plan': tasks}


def register_routes(app, env):
    from flask import jsonify, request

    def operations_route():
        try:
            authenticated = bool(env['is_login']())
        except Exception:
            authenticated = False
        if not authenticated:
            return jsonify(success=False, message='请先登录 Binding'), 401
        try:
            with env['_config_lock']:
                current = env['_reload_config_data']()
            return jsonify(success=True, data=operations_state(env, current))
        except Exception:
            # No raw engine exceptions, paths, or configuration escape here.
            return jsonify(success=True, data={'status': 'online',
                           'scheduler': _scheduler_state(env), 'capabilities': {}, 'week_plan': []})

    app.add_url_rule('/api/binding/admin/operations', 'binding_admin_operations', operations_route, methods=['GET'])

    def config_route():
        if not env['is_login']():
            return jsonify(success=False, message='请先登录 Binding'), 401
        try:
            with env['_config_lock']:
                current = env['_reload_config_data']()
                if request.method == 'POST':
                    body = request.get_json(silent=True)
                    if not isinstance(body, dict) or set(body) != {'patch', 'revision'}:
                        raise ValueError('配置保存参数不正确')
                    if body['revision'] != revision(current):
                        return jsonify(success=False, message='配置已在其他页面或后台更新，请刷新后重新修改'), 409
                    updated = merge_patch(current, body['patch'])
                    from film_share.registration_schedule import record_schedule_edits
                    linked_schedule = record_schedule_edits(current, updated)
                    if env['_save_config_to_db'](updated) is not True:
                        return jsonify(success=False, message='配置未确认保存，请刷新核对'), 502
                    if linked_schedule:
                        committed = env['_reload_config_data']()
                        if any(committed.get(key) != updated.get(key) for key in ('accounts', 'tasklist')):
                            return jsonify(success=False, message='转存计划保存结果无法核对，请刷新'), 502
                        record_schedule_edits(current, updated, saved=True)
                    env['config_data'] = updated
                    factory = env.get('AdapterFactory')
                    if factory:
                        factory.clear_cache()
                    invalidate = env.get('invalidate_all')
                    if invalidate:
                        invalidate()
                    if updated.get('crontab'):
                        env['reload_tasks']()
                    elif 'crontab' in body['patch'] and env.get('scheduler'):
                        for job in env['scheduler'].get_jobs():
                            if not job.id.startswith('sync_'):
                                env['scheduler'].remove_job(job.id)
                    current = updated
                return jsonify(success=True, data=public_state(env, current))
        except ValueError as error:
            return jsonify(success=False, message=str(error)), 400
        except Exception:
            return jsonify(success=False, message='配置处理失败，请刷新核对保存结果'), 502

    app.add_url_rule('/api/binding/admin/config', 'binding_admin_config', config_route, methods=['GET', 'POST'])

    if getattr(app, 'view_functions', {}).get('run_script_now'):
        def native_run():
            if not env['is_login']():
                return jsonify(success=False, message='请先登录 Binding'), 401
            try:
                body = request.get_json(silent=True)
                if not isinstance(body, dict):
                    raise ValueError('运行参数不正确')
                if set(body) == {'quark_test'} and body['quark_test'] is True:
                    return app.view_functions['run_script_now']()
                retry = body.get('retry_paused', False)
                if (set(body) - {'tasklist', 'revision', 'retry_paused'} or type(retry) is not bool
                        or not isinstance(body.get('tasklist'), list) or not body['tasklist']):
                    raise ValueError('请选择要运行的转存任务')
                with env['_config_lock']:
                    current = env['_reload_config_data']()
                    if body.get('revision') != revision(current):
                        return jsonify(success=False, message='任务配置已变化，请刷新后重新运行'), 409
                    saved_keys = {f'task:{i}': revision(task) for i, task in enumerate(current.get('tasklist', []))}
                    keys = set(saved_keys.values())
                    accounts = current.get('accounts', [])
                    resolved = merge_patch(current, {'tasklist': body['tasklist']})['tasklist']
                    selected = []
                    seen = set()
                    for row, task in zip(body['tasklist'], resolved):
                        key = revision(task)
                        ref = row.get('_binding_ref')
                        if (key not in keys or key in seen or row.get('_binding_task_key', key) != key
                                or (ref is not None and saved_keys.get(ref) != key)):
                            raise ValueError('任务重复或配置已变化，请刷新后重试')
                        seen.add(key)
                        name = task.get('account_name', '')
                        if name not in ('', 'auto'):
                            matches = [account for account in accounts if account.get('name') == name]
                            if len(matches) != 1 or matches[0].get('enabled') is False:
                                raise ValueError('任务所选账号已停用或不存在，请重新选择')
                        if task.get('shareurl_ban') and not retry:
                            raise ValueError('请重新核验来源后运行')
                        # TASKLIST is private to this manual subprocess. The
                        # scheduler keeps reading the saved pause marker.
                        manual = {k: v for k, v in task.items() if k != 'shareurl_ban'}
                        if manual.get('runweek') == []:
                            del manual['runweek']
                        selected.append(manual)
                    body.clear()
                    body['tasklist'] = selected
                # The bundled execution guard is installed after this route.
                return app.view_functions['run_script_now']()
            except (ValueError, TypeError) as error:
                return jsonify(success=False, message=str(error)), 400
        app.add_url_rule('/api/binding/admin/run', 'binding_admin_run', native_run, methods=['POST'])

    original_sync_save = getattr(app, 'view_functions', {}).get('save_sync_tasks')
    if original_sync_save:
        @wraps(original_sync_save)
        def safe_sync_save():
            if not env['is_login']():
                return jsonify(success=False, message='请先登录 Binding'), 401
            try:
                body = request.get_json(silent=True)
                tasks = body.get('sync_tasks') if isinstance(body, dict) else None
                if not isinstance(tasks, list):
                    raise ValueError('同步任务格式不正确')
                identifiers = set()
                from apscheduler.triggers.cron import CronTrigger
                for task in tasks:
                    if not isinstance(task, dict) or not isinstance(task.get('task_id'), str) or not task['task_id'] or task['task_id'] in identifiers or not isinstance(task.get('taskname'), str) or not task['taskname'].strip():
                        raise ValueError('同步任务名称或标识不正确')
                    identifiers.add(task['task_id'])
                    for key in ('source_dir', 'dest_dir'):
                        _validate_sync_browse_path(env, task.get(key, ''))
                    root = os.path.realpath(env.get('DATAFILES_DIR', './datafiles'))
                    source = os.path.realpath(os.path.join(root, task.get('source_dir', '')))
                    destination = os.path.realpath(os.path.join(root, task.get('dest_dir', '')))
                    if os.path.commonpath((os.path.normcase(source), os.path.normcase(destination))) == os.path.normcase(source):
                        raise ValueError('同步目标不能与来源相同或位于来源目录中')
                    if task.get('sync_mode') not in ('incremental', 'overwrite') or task.get('match_mode') not in ('full_name', 'name_only', 'md5'):
                        raise ValueError('同步模式或匹配方式不正确')
                    if task.get('cron'):
                        CronTrigger.from_crontab(task['cron'])
                    if task.get('regex_filter'):
                        re.compile(task['regex_filter'])
                with env['_config_lock']:
                    current = env['_reload_config_data']()
                    for task in current.get('tasklist', []):
                        link = task.get('sync_task_config') or {}
                        if link.get('enable') and link.get('sync_task_id') not in identifiers:
                            raise ValueError('该同步任务仍被转存任务关联，请先取消关联')
                return original_sync_save()
            except (ValueError, TypeError, OSError, re.error) as error:
                return jsonify(success=False, message=str(error)), 400
        app.view_functions['save_sync_tasks'] = safe_sync_save

    # Keep the pinned vendor implementation untouched while guarding its weak
    # string-prefix check, including sibling directories and symlink traversal.
    original_browse = getattr(app, 'view_functions', {}).get('sync_browse')
    if original_browse:
        @wraps(original_browse)
        def safe_sync_browse(*args, **kwargs):
            try:
                authenticated = bool(env['is_login']())
            except Exception:
                authenticated = False
            if not authenticated:
                return jsonify(success=False, message='请先登录 Binding'), 401
            try:
                _validate_sync_browse_path(env, request.args.get('path', ''))
            except (ValueError, OSError, TypeError):
                return jsonify(success=False, message='只能浏览 datafiles 目录内的相对路径'), 400
            return original_browse(*args, **kwargs)

        app.view_functions['sync_browse'] = safe_sync_browse
