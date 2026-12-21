"""Verify an owned share against fresh files in an exact destination directory."""
from datetime import datetime, timezone
import math
from urllib.parse import urlsplit

from .cas_client import CasClient, CasError, UnknownOutcome, ExistingShareLookupUnsupported
from .episodes import MAX_EPISODES, file_episode
from .incremental_selection import owned_file_coverage
from .transfer_links import TransferLinks
from .remote_library import service_identity


def _source_key(url):
    try:
        value = urlsplit(url)
        if (value.scheme != 'https' or value.hostname not in ('pan.baidu.com', 'pan.quark.cn')
                or value.username or value.password or value.port
                or not value.path.startswith('/s/') or not value.path[3:]
                or '/' in value.path[3:]):
            return None
        return value.hostname, value.path
    except (ValueError, TypeError):
        return None


def _share_key(url):
    try:
        return _source_key(url) if not urlsplit(url).fragment else None
    except (ValueError, TypeError):
        return None


def _coverage(snapshot, account, drive, path, season, numbers):
    if (not isinstance(snapshot, dict) or snapshot.get('complete') is not True
            or snapshot.get('account_name') != account or snapshot.get('drive_type') != drive
            or not isinstance(snapshot.get('files'), list)):
        return {}
    prefix, result = path.rstrip('/') + '/', {}
    for entry in snapshot['files']:
        if (not isinstance(entry, dict) or not isinstance(entry.get('path'), str)
                or not entry['path'].startswith(prefix)):
            return {}
        episode, size, fid = file_episode(entry, season, path), entry.get('size'), entry.get('fid')
        if (episode in numbers and type(size) in (int, float) and math.isfinite(size) and size > 0
                and isinstance(fid, str) and fid):
            result.setdefault(episode, set()).add((entry['path'][len(prefix):], size, fid))
    return result


class OwnShares:
    def __init__(self, path, credentials, client_factory=CasClient):
        self.path, self.credentials, self.client_factory = path, credentials, client_factory

    def permanent(self, service, account, drive, path, folder_id, *, existing_only=False):
        """Resolve a catalog get/copy action, independently of episode notifications.

        The bridge reads the exact folder and current expiry. Normal get/copy
        actions may create a share; existing_only guarantees lookup without
        creation or replacement. A URL alone is not proof.
        """
        def result(state, reason):
            return {'state': state, 'reason': reason}

        if (type(existing_only) is not bool or drive not in ('quark', 'baidu') or not isinstance(account, str) or not account
                or not isinstance(path, str) or not path.startswith('/') or path == '/'
                or '\x00' in path or '\\' in path or path.endswith('/') or '//' in path
                or any(part in ('.', '..') for part in path.split('/'))
                or not isinstance(folder_id, str) or not folder_id or folder_id in ('0', '/')):
            return result('needs_review', '请先选择有效的独立网盘目录，再获取永久分享链接')
        credentials = self.credentials()
        if not service or service != service_identity(*credentials):
            return result('needs_review', '网盘连接已变化，请刷新作品仓库后重试')
        try:
            options = {'existing_only': True} if existing_only else {}
            share = self.client_factory(*credentials).own_share(
                account, path, require_permanent=True, expected_folder_id=folder_id, **options)
            state = share.get('state')
            if state != 'available':
                if existing_only and state == 'not_shared':
                    return result('not_shared', '此目录没有已有永久分享链接，本次未创建新分享')
                provider_reasons = {
                    'no_shareable_files': ('needs_review', '夸克提示此目录没有可分享的文件，请在夸克网盘核对目录内容'),
                    'share_history_unavailable': ('unavailable', '已有分享记录暂时无法读取，请检查账号登录状态后重试；本次未创建新分享'),
                    'share_history_incomplete': ('unavailable', '已有分享记录未能完整核对，请稍后重试；本次未创建新分享'),
                    'share_lookup_unavailable': ('unavailable', '已有分享的链接或提取码读取失败，请稍后重试；本次未创建新分享'),
                    'folder_lookup_unavailable': ('unavailable', '无法读取所选网盘目录，请刷新仓库并检查账号登录状态'),
                    'share_verification_unavailable': ('needs_review', '永久分享的有效性或目录归属未能确认，请稍后重试'),
                    'share_creation_unknown': ('unknown', '分享创建结果尚未确认；稍后再核对，不会重复创建'),
                }
                if share.get('reason_code') in provider_reasons:
                    return result(*provider_reasons[share['reason_code']])
                reasons = {
                    'pending': '网盘正在生成永久分享，稍后再次点击复制即可继续核对',
                    'unknown': '分享创建结果尚未确认；稍后再核对，不会重复创建',
                    'waiting_files': '网盘正在执行转存，请等待完成后再复制',
                    'needs_review': '未能确认此目录的永久分享或所属账号，请检查网盘分享设置',
                    'unavailable': '暂时无法读取网盘分享，请检查账号登录状态后重试',
                }
                return result(state if state in reasons else 'unavailable',
                              reasons.get(state, reasons['unavailable']))
            url = share.get('url', '')
            key = _share_key(url)
            if (share.get('owned') is not True or share.get('permanent') is not True
                    or share.get('account_name') != account or share.get('drive_type') != drive
                    or share.get('savepath') != path or share.get('folder_id') != folder_id
                    or not key or key[0] != {'quark': 'pan.quark.cn', 'baidu': 'pan.baidu.com'}[drive]):
                return result('needs_review', '分享的目录、所属账号或永久有效期未通过验证，暂不复制')
            if service != service_identity(*self.credentials()):
                return result('needs_review', '网盘连接已变化，本次分享核对结果已作废')
            return {'state': 'verified', 'url': url, 'permanent': True,
                    'reason': '已核实自己网盘中此目录的永久分享',
                    'verified_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        except ExistingShareLookupUnsupported:
            return result('unavailable', '当前转存引擎不支持只读查询已有分享，请更新一体化部署；本次未创建新分享')
        except UnknownOutcome:
            return result('unknown', '分享创建结果尚未确认；稍后再核对，不会重复创建')
        except (CasError, ValueError, OSError, KeyError, TypeError):
            return result('unavailable', '暂时无法读取网盘分享，请检查账号登录状态后重试')

    def ensure(self, service, account, drive, path, episode_numbers, season,
               provided_url='', source_url=''):
        if (not isinstance(episode_numbers, (list, tuple, set)) or not episode_numbers
                or any(type(n) is not int or not 1 <= n <= MAX_EPISODES for n in episode_numbers)
                or type(season) is not int or season < 1
                or drive not in ('quark', 'baidu') or not isinstance(account, str) or not account
                or not isinstance(path, str) or not path.startswith('/') or path == '/'
                or any(part in ('.', '..') for part in path.split('/'))):
            return {'state': 'needs_review', 'reason': '请核对账号、独立保存目录、季数和新增集数'}
        return self._verify(service, account, drive, path, episode_numbers, provided_url, [source_url],
                            lambda snapshot: _coverage(snapshot, account, drive, path, season, episode_numbers))

    def ensure_registered(self, service, binding, instalments, provided_url=''):
        target = binding['target']
        account, drive, path = target['account'], target['drive'], target['path']
        folder_id = binding.get('folder_id') or target.get('folder_id')
        if not folder_id or folder_id in ('0', '/') or not instalments:
            return {'state': 'waiting_files', 'reason': '等待核实登记作品的目标目录'}
        wanted = {(season, unit, number, part) for season, unit, number, parts in instalments for part in parts or ('',)}

        required_full = {(season, unit, n, '') for season, unit, n, parts in binding.get('required_full', [])
                         if unit == '期' and not parts}

        def coverage(snapshot):
            if (snapshot.get('folder_id') != folder_id or snapshot.get('account_name') != account
                    or snapshot.get('drive_type') != drive):
                return {}
            return owned_file_coverage(binding['resource'], snapshot, path, wanted=wanted, required_full=required_full)

        return self._verify(service, account, drive, path, wanted, provided_url, binding['source_urls'],
                            coverage, folder_id, target['account_fingerprint'])

    def _verify(self, service, account, drive, path, wanted, provided_url, source_urls, coverage,
                folder_id='', fingerprint=''):
        def result(state, reason):
            return {'state': state, 'reason': reason}

        sources = {_source_key(value) for value in source_urls}
        if provided_url and (not _share_key(provided_url)
                             or _share_key(provided_url) in sources):
            return result('needs_review', '自有分享不能使用转存来源链接，请核对自己的分享')
        credentials = self.credentials()
        if not service or service != service_identity(*credentials):
            return result('needs_review', '转存服务已变化，请重新核对')
        client = self.client_factory(*credentials)
        try:
            if fingerprint and TransferLinks._account_fingerprint(client.read_data(), drive, account) != fingerprint:
                return result('needs_review', '登记的网盘账号已变化，请重新核对')
            expected = coverage(client.followup_snapshot(account, path))
            if not set(wanted).issubset(expected):
                return result('waiting_files', '新增正片尚未全部出现在自己的网盘，暂不通知')
            share = client.own_share(account, path, provided_url=provided_url,
                                     require_permanent=True, include_files=True,
                                     **({'expected_folder_id': folder_id} if folder_id else {}))
            if share.get('state') != 'available':
                state = share.get('state')
                return result(state if state in ('unknown', 'needs_review', 'waiting_files') else 'unavailable',
                              '自有分享正在核对；结果不明时不会重复创建' if state == 'unknown'
                              else '自有分享尚不可验证，保留更新稍后检查')
            url = share.get('url', '')
            if (share.get('owned') is not True or share.get('complete') is not True
                    or share.get('permanent') is not True
                    or share.get('account_name') != account or share.get('drive_type') != drive
                    or share.get('savepath') != path or not _share_key(url)
                    or (folder_id and share.get('folder_id') != folder_id)
                    or _share_key(url) in sources
                    or _share_key(url)[0] != {'quark': 'pan.quark.cn', 'baidu': 'pan.baidu.com'}[drive]
                    or not isinstance(share.get('files'), list)):
                return result('needs_review', '分享的所属账号、保存目录、永久有效期或完整性未通过验证')
            visible = {(entry.get('path'), entry.get('size')) for entry in share['files']
                       if isinstance(entry, dict) and isinstance(entry.get('path'), str)
                       and type(entry.get('size')) in (int, float)
                       and math.isfinite(entry['size']) and entry['size'] > 0}
            if any(not ({(p, size) for p, size, _ in expected[n]} & visible) for n in wanted):
                return result('waiting_files', '自己的分享中尚未完整显示新增正片，暂不通知')
            latest = coverage(client.followup_snapshot(account, path))
            if any(not ({(p, size) for p, size, fid in expected[n] & latest.get(n, set())} & visible)
                   for n in wanted):
                return result('waiting_files', '验证期间自己的网盘内容仍有变化，等待稳定后再通知')
            # Verify again after share creation: never publish a link from an old service.
            if service != service_identity(*self.credentials()):
                return result('needs_review', '转存服务已变化，本次验证结果已作废')
            return {'state': 'verified', 'url': url, 'reason': '自己的网盘与分享均已核实新增正片',
                    'verified_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        except UnknownOutcome:
            return result('unknown', '分享创建结果不明，先核对结果，不会重复创建')
        except (CasError, ValueError, OSError, KeyError, TypeError):
            return result('unavailable', '自有网盘或分享暂时无法核对，保留更新稍后检查')
