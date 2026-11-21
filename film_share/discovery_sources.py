"""Public discovery configuration and write-only service credentials."""
import json
import re
import uuid
from urllib.parse import urlsplit

from . import resource_discovery

SERVICE_KINDS = {'cloudsaver', 'pansou', 'pansousuo', 'net'}
SOURCE_KINDS = resource_discovery.SOURCE_KINDS | SERVICE_KINDS | {'telegram'}
SECRET_SETTING = 'resource_source_secrets'
DEFAULT_RESOURCE_SOURCES = [
    {"id": "swangpan", "name": "网盘资源站", "url": "https://www.swangpan.com/", "kind": "html", "enabled": True},
    {"id": "pansousuo-backup", "name": "盘搜所备用 API", "url": "", "kind": "pansousuo", "enabled": False},
]


def service_url(value, *, proxy=False):
    if not isinstance(value, str) or len(value) > 2000 or any(char.isspace() or ord(char) < 32 for char in value) or '\\' in value:
        raise ValueError('服务地址格式不正确')
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ({'http'} if proxy else {'http', 'https'}) or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.port == 0 or (proxy and parsed.path not in ('', '/'))):
            raise ValueError
    except ValueError:
        raise ValueError('请填写不含凭据或查询参数的 HTTP(S) 服务地址；代理使用 HTTP 地址') from None
    return value.rstrip('/')


def validate_source(item, *, default_id=''):
    fields = {'id', 'name', 'url', 'kind', 'enabled', 'search_param', 'page_param', 'username', 'proxy_url',
              'password', 'api_token', 'password_configured', 'api_token_configured', 'clear_password', 'clear_api_token'}
    if not isinstance(item, dict) or set(item) - fields:
        raise ValueError('资源来源格式不正确')
    identifier, name, url = item.get('id', default_id), item.get('name'), item.get('url')
    kind, enabled = item.get('kind', 'html'), item.get('enabled', True)
    if (not isinstance(identifier, str) or not identifier.strip() or len(identifier.strip()) > 100
            or not isinstance(name, str) or not name.strip() or len(name.strip()) > 100
            or not isinstance(url, str) or len(url) > 2000 or type(enabled) is not bool
            or not isinstance(kind, str) or kind not in SOURCE_KINDS):
        raise ValueError('资源来源名称、地址、类型或启用状态不正确')
    row = dict(id=identifier.strip(), name=name.strip(), url=url.strip(), kind=kind, enabled=enabled)
    if kind in SERVICE_KINDS:
        if row['url']:
            row['url'] = service_url(row['url'])
        elif enabled:
            raise ValueError('启用搜索服务前请填写服务地址')
    else:
        resource_discovery._url(row['url'])
        if kind == 'telegram':
            parsed = urlsplit(row['url'])
            if (parsed.hostname != 't.me' or parsed.query or parsed.fragment
                    or not re.fullmatch(r'/s/[A-Za-z][A-Za-z0-9_]{3,31}/?', parsed.path)):
                raise ValueError('公开频道地址应为 https://t.me/s/频道名')
            row['url'] = row['url'].rstrip('/')
    for key in ('search_param', 'page_param'):
        if key in item:
            value = item[key]
            if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,30}', value):
                raise ValueError('资源来源搜索参数格式不正确')
            row[key] = value
    if kind in SERVICE_KINDS:
        username = item.get('username', '')
        if not isinstance(username, str) or len(username) > 200 or any(ord(char) < 32 for char in username):
            raise ValueError('搜索服务用户名格式不正确')
        row['username'] = username.strip()
    if kind in SERVICE_KINDS | {'telegram'} and item.get('proxy_url'):
        row['proxy_url'] = service_url(item['proxy_url'], proxy=True)
    elif item.get('proxy_url'):
        raise ValueError('此来源类型不使用频道代理设置')
    for key in ('password', 'api_token'):
        value = item.get(key, '')
        if not isinstance(value, str) or len(value) > 4000 or any(char in value for char in '\r\n\x00'):
            raise ValueError('搜索服务凭据格式不正确')
        if value and kind not in SERVICE_KINDS:
            raise ValueError('此来源类型不使用服务凭据')
        for flag in (f'{key}_configured', f'clear_{key}'):
            if flag in item and type(item[flag]) is not bool:
                raise ValueError('凭据状态格式不正确')
    return row


def _identity(row):
    return json.dumps([row.get('kind'), row.get('url', '').rstrip('/'), row.get('username', '')], ensure_ascii=False)


def merge_secret(row, incoming, previous=None):
    previous = previous or {}
    old = previous if previous.get('identity') == _identity(row) else {}
    values = {}
    for key in ('password', 'api_token'):
        values[key] = '' if incoming.get(f'clear_{key}') else incoming.get(key) or old.get(key, '')
    revision = old.get('revision')
    if not revision or any(values[key] != old.get(key, '') for key in values):
        revision = uuid.uuid4().hex
    return dict(identity=_identity(row), revision=revision, **values)


def public_source(row, secret=None):
    result = {key: value for key, value in row.items()
              if key in {'id','name','url','kind','enabled','search_param','page_param','username','proxy_url'}}
    if row.get('kind') in SERVICE_KINDS:
        secret = secret if secret and secret.get('identity') == _identity(row) else {}
        result.update(password_configured=bool(secret.get('password')), api_token_configured=bool(secret.get('api_token')))
    return result


def runtime_source(row, secret=None):
    result = public_source(row, secret)
    if row.get('kind') in SERVICE_KINDS:
        secret = secret if secret and secret.get('identity') == _identity(row) else {}
        result.update(_password=secret.get('password', ''), _api_token=secret.get('api_token', ''),
                      _secret_revision=secret.get('revision', ''))
    return result
