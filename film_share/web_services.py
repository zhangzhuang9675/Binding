"""Web use cases; configuration and previews never send messages or submit saves."""
import os
import hashlib
import hmac
import json
import secrets
import time
import sqlite3
import re
from dataclasses import asdict
from contextlib import closing
from functools import cache
from pathlib import Path
from string import Formatter
from urllib.parse import urlsplit

from .cas_client import CasClient, CasError
from .catalog import directory_children, parse_inventory, work_from_fields
from .matching import resolve
from .models import Drive, DriveResult
from .store import Store
from .project_sender import ProjectSender
from .web_store import WEB_SCHEMA_VERSION, WebStore
from .workflow import can_deliver_group_message
from .status_contract import attach
from .remote_library import RemoteLibrary, account_fingerprint, service_identity
from .engine_proxy import EngineConnection
from .resources import Resources, ordered_drive_sources
from .registration_run_guard import RegistrationRunUnverified, registration_run_scope
from .registration_transfer_review import pending_transfers
from .registration_tasks import register_tasks, track_confirmed_tasks
from .registration_retirement import retire_removed_sources, retire_tasks, stop_delivery
from .registration_sync import RegistrationSync
from .registration_owned_sync import RegistrationOwnedSync
from .followup import Followups
from .delivery_queue import DeliveryQueue
from .agent_health import AgentHealth
from .channel_sessions import XiaohongshuSessions
from .own_shares import OwnShares
from .catalog_share_cache import CatalogShareCache
from .catalog_titles import CatalogTitles
from .notification_titles import notification_title
from .share_preview import render_existing_shares
from .resource_catalog import registration_titles, registration_prefill, _task_title
from .transfer_links import TransferLinks
from .update_notifications import UpdateNotifications
from .transfer_runs import TransferRunStore
from .engine_run_store import EngineRunStore
from . import resource_discovery
from .discovery_hub import DiscoveryHub
from . import discovery_sources
from . import hot_titles, selection_integration
from .auto_selection import AutoSelection


DEFAULT_RESOURCE_SOURCES = discovery_sources.DEFAULT_RESOURCE_SOURCES

DEFAULTS = {
    "cas_base_url": "", "baidu_account": "", "quark_account": "",
    "baidu_save_path": "/影视", "quark_save_path": "/影视",
    "message_template": "《{title}》\n{progress}\n\n百度网盘：{baidu_url}\n夸克网盘：{quark_url}",
}

VARIABLES = {"title", "progress", "baidu_url", "quark_url"}


def validate_template(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 10000:
        raise ValueError("模板不能为空，且不能超过 10000 字")
    try:
        for _, field, spec, conversion in Formatter().parse(value):
            if field is not None and (field not in VARIABLES or spec or conversion):
                raise ValueError
    except ValueError:
        raise ValueError("模板只支持 {title}、{progress}、{baidu_url}、{quark_url} 变量") from None


class WebApp:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.web_path = self.data_dir / "web.sqlite3"
        self.core_path = str(self.data_dir / "state.sqlite3")
        self.engine = EngineConnection(os.environ['BINDING_ENGINE_FILE']) if os.environ.get('BINDING_ENGINE_FILE') else None
        with WebStore(self.web_path), Store(self.core_path):
            pass
        with Store(self.core_path) as core:
            core.recover_reserved()
        self.transfer_runs = TransferRunStore(self.web_path)
        self.engine_runs = EngineRunStore(self.web_path)
        self.transfer_runs.recover_stale()
        self.engine_runs.recover_stale()
        with WebStore(self.web_path) as store:
            store.cleanup_history()
        self.resources = Resources(self.web_path)
        self.owned_sync = RegistrationOwnedSync(self)
        self.registration_sync = RegistrationSync(self, owned=self.owned_sync)
        self.discovery = DiscoveryHub(self.web_path)
        self.remote = RemoteLibrary(self.web_path, self.credentials)
        # Binding keeps task associations in its own database.  The vendor
        # tasklist remains untouched; this reader is only used for exact
        # matching and never returns credentials to the browser.
        self.transfer_links = TransferLinks(self.web_path, self.credentials, self._read_transfer_data)
        self.followups = Followups(self.web_path, self.credentials, self.resources,
                                   title_resolver=self._notification_title,
                                   replacement_searcher=self._search_replacement_sources, registration_managed=True)
        self.deliveries = DeliveryQueue(self.web_path)
        self.agent_health = AgentHealth(self.web_path)
        self.project_sender = ProjectSender(self.data_dir / "sender" / "sender.json",
                                            self.sender_agent_authorized, self.agent_health.state)
        self.xiaohongshu = XiaohongshuSessions(self.web_path, self.agent_health)
        self.own_shares = OwnShares(self.web_path, self.credentials)
        self.catalog_shares = CatalogShareCache(self.web_path)
        self.catalog_titles = CatalogTitles(self.web_path)
        self.update_notifications = UpdateNotifications(self.web_path, self.credentials, self.followups,
                                                        self.deliveries, self._verified_update_links,
                                                        title_resolver=self._notification_title,
                                                        channel_ready=self._notification_channel_ready,
                                                        registration_inventories=self._notification_inventories,
                                                        registration_baseline=self._registration_baseline,
                                                        registration_title_resolver=self._registration_title)
        self.auto_selection = AutoSelection(
            self.web_path, lambda kinds, limit=30: hot_titles.fetch_hot(kinds, limit=limit),
            self._selection_search, self._selection_library)

    def _selection_library(self):
        return selection_integration.library_snapshot(self)

    def _notification_channel_ready(self, channel):
        if channel == 'qq':
            return True
        if channel == 'xiaohongshu':
            return bool(self.xiaohongshu.state().get('ready'))
        return False

    def _selection_search(self, title):
        return selection_integration.search_current_sources(self, title)

    def _search_replacement_sources(self, row):
        """Search enabled discovery sources for one follow-up replacement.

        The follow-up core receives only current evidence selected through
        ``prefill``.  It never consumes the candidate table's historical link
        aggregate and it never saves a registration or submits a transfer.
        """
        sources = [source for source in self._discovery_sources() if source.get('enabled') is True]
        if not sources:
            return {'items': [], 'sources': [], 'failure_code': 'resource_search_unavailable',
                    'failure_reason': '请先启用至少一个资源来源'}
        title = str(row.get('_replacement_title') or row.get('title', '') or '')[:200]
        result = self.discovery.search(sources, title,
                                       raise_single_error=False, fresh=True)
        items = []
        seen = set()
        for item in result.get('items', []):
            if not isinstance(item, dict) or type(item.get('id')) is not int:
                continue
            for evidence in item.get('sources', []):
                if not isinstance(evidence, dict):
                    continue
                try:
                    detail = self.discovery.prefill(
                        item['id'], sources,
                        source_id=evidence.get('source_id'),
                        source_url=evidence.get('source_url'))
                except (ValueError, KeyError, TypeError):
                    continue
                drive = row.get('drive')
                url = detail.get(drive + '_url', '') if isinstance(detail, dict) else ''
                if not url or url in seen:
                    continue
                seen.add(url)
                items.append({**detail, 'id': item['id'],
                              'candidate_title': item.get('title', ''),
                              'candidate_id': item['id'],
                              'source_id': evidence.get('source_id', ''),
                              'source_url': evidence.get('source_url', '')})
        failures = [item for item in result.get('sources', [])
                    if isinstance(item, dict) and item.get('status') == 'error']
        return {'items': items, 'sources': [
                    {'source_id': str(item.get('source_id', ''))[:100],
                     'status': item.get('status', ''), 'error': str(item.get('error', ''))[:120]}
                    for item in result.get('sources', []) if isinstance(item, dict)],
                'failure_code': 'resource_search_unavailable' if failures and not items else '',
                'failure_reason': '已启用资源来源暂时无法搜索' if failures and not items else ''}

    def auto_selection_prefill(self, payload):
        return selection_integration.prefill_selection(self, payload)

    def auto_selection_run(self, payload):
        if payload == {}:
            return self.auto_selection.request_run()
        if payload == {'retry_failed': True}:
            return self.auto_selection.request_retry_failed()
        raise ValueError('立即选片参数不正确')

    def _notification_title(self, service, work_key, fallback, drives, db):
        return notification_title(self.catalog_titles, self.core_path, service, fallback, drives, db)

    def _registration_title(self, service, work_key, fallback, drives, db):
        return notification_title(self.catalog_titles, self.core_path, service, fallback, drives, db, registered_work=work_key)

    def _catalog_work_key(self, title, year=None, season=None):
        """Return a uniquely bound work identity for an exact catalog title.

        Formal titles are display metadata, so a catalog selection must reuse an
        existing work key when one can be identified exactly. Similar names and
        ambiguous year/season variants deliberately fall back to a new identity.
        """
        if not isinstance(title, str) or not title.strip():
            return None
        service = self.service_id()
        if not service:
            return None
        candidates = set()
        with Store(self.core_path) as core:
            works = list(core.db.execute('SELECT key,year,season FROM works'))
            for key, stored_year, stored_season in works:
                if year is not None and stored_year != year:
                    continue
                if season is not None and stored_season != season:
                    continue
                folders = (*core.folders_for(key), *self.remote.folders(service, key))
                if any(self.catalog_titles.metadata(service, folder)['formal_title'] == title.strip()
                       for folder in folders):
                    candidates.add(key)
        return next(iter(candidates)) if len(candidates) == 1 else None

    def _display_title(self, work_key, fallback, *, db=None):
        """Resolve the current formal title without changing persisted history."""
        if not isinstance(work_key, str) or not work_key:
            return fallback, ''
        service = self.service_id()
        if not service:
            return fallback, ''
        own_db = db is None
        connection = db or sqlite3.connect(self.web_path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with Store(self.core_path) as core:
                folders = (*core.folders_for(work_key), *self.remote.folders(service, work_key))
            if not folders:
                return fallback, ''
            drives = [{'drive': str(folder.drive), 'account': folder.account, 'path': folder.path}
                      for folder in folders]
            try:
                return self._notification_title(service, work_key, fallback, drives, connection), ''
            except (ValueError, KeyError, TypeError) as error:
                return fallback, str(error)
        finally:
            if own_db:
                connection.close()

    def _associated_folders(self, service, work_key):
        """Return only folders explicitly bound to this stable work key."""
        with Store(self.core_path) as core:
            folders = list(core.folders_for(work_key))
        folders.extend(self.remote.folders(service, work_key))
        unique = {}
        for folder in folders:
            unique[self.catalog_titles.identity(folder)] = folder
        return tuple(unique.values())

    def _read_transfer_data(self):
        """Read the current private task snapshot for server-side matching."""
        if not self.service_id():
            return {'accounts': [], 'tasklist': []}
        return CasClient(*self.credentials()).read_data()

    def _work_task_candidates(self, resource, *, data=None):
        try:
            if data is None:
                data = self._read_transfer_data()
            tasks = data if isinstance(data, dict) else {'tasklist': []}
            folders = self._associated_folders(self.service_id(), resource['work_key'])
            submissions = self._resource_submissions(resource['work_key'])
            return self.transfer_links.candidates(resource['work_key'], resource, tasks=tasks,
                                                  folders=folders, submissions=submissions)
        except (CasError, OSError, ValueError, KeyError, TypeError):
            return []

    def _resource_target_path_fallback(self, resources):
        """Fill empty display paths from one exact confirmed task link.

        Older registrations may have no target path in their payload while
        the confirmed task association has the actual destination.  Returning
        a projection keeps the resource identity and stored payload intact.
        A path is used only when one unique path exists for the same resource
        and drive.
        """
        if not resources:
            return resources
        try:
            service = self.service_id()
            if not service:
                return resources
            with WebStore(self.web_path) as store:
                rows = store.db.execute(
                    'SELECT resource_id,drive,save_path FROM transfer_task_links '
                    'WHERE service=? AND resource_id IS NOT NULL',
                    (service,)).fetchall()
        except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            return resources
        paths = {}
        for row in rows:
            resource_id, drive, save_path = row['resource_id'], row['drive'], row['save_path']
            if type(resource_id) is not int or drive not in ('baidu', 'quark'):
                continue
            normalized = self._migration_path(save_path)
            if normalized:
                paths.setdefault((resource_id, drive), set()).add(normalized)
        projected = []
        for resource in resources:
            visible = dict(resource)
            resource_id = visible.get('id')
            for drive in ('baidu', 'quark'):
                field = drive + '_save_path'
                if isinstance(visible.get(field), str) and visible[field].strip():
                    continue
                candidates = paths.get((resource_id, drive), set())
                if len(candidates) == 1:
                    visible[field] = next(iter(candidates))
            projected.append(visible)
        return projected

    @staticmethod
    def _migration_path(value):
        if not isinstance(value, str):
            return ''
        value = re.sub(r'/+', '/', value.strip())
        if not value:
            return ''
        if not value.startswith('/'):
            value = '/' + value
        return value.rstrip('/') or '/'

    def migration_associations(self):
        """Build a redacted, read-only migration association review.

        The legacy migration copies the engine task list but deliberately does
        not guess Binding's business records.  This projection compares the
        current task snapshot with saved Binding resources using a source URL
        and the configured default destination path.  It never writes a
        relationship; confirmation goes through ``link_resource_task`` which
        re-reads and validates the task key and index.
        """
        service = self.service_id()
        empty = {'status': 'unavailable', 'message': '', 'tasks': [],
                 'counts': {'linked': 0, 'suggested': 0, 'needs_review': 0, 'unmatched': 0}}
        if not service:
            empty['message'] = '尚未连接转存服务，无法读取迁移任务'
            return empty
        try:
            data = self._read_transfer_data()
            if not isinstance(data, dict):
                raise ValueError('转存服务返回格式不正确')
            tasklist = data.get('tasklist', data.get('tasks', []))
            if not isinstance(tasklist, list):
                raise ValueError('转存任务列表格式不正确')
            resources = self.resources.all()
            with WebStore(self.web_path) as store:
                settings = store.settings()
                linked_rows = [dict(row) for row in store.db.execute(
                    'SELECT task_key,resource_id,work_key,drive,account,save_path FROM transfer_task_links WHERE service=?',
                    (service,))]
                folder_rows = [dict(row) for row in store.db.execute(
                    'SELECT drive,account,fid,name,path FROM remote_folders WHERE service=?',
                    (service,))]
        except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            empty['message'] = '无法读取当前转存任务，请先检查连接和账号'
            return empty

        accounts = self.transfer_links._accounts(data)
        linked_by_key = {}
        for row in linked_rows:
            linked_by_key.setdefault(row.get('task_key'), []).append(row)
        resource_by_id = {row.get('id'): row for row in resources if isinstance(row.get('id'), int)}
        result = []
        counts = dict(empty['counts'])
        for index, task in enumerate(tasklist):
            if not isinstance(task, dict):
                continue
            summary = self.transfer_links._task_summary(task, index, accounts)
            task_key = summary.get('task_key', '')
            linked = linked_by_key.get(task_key, [])
            linked_resource = next((resource_by_id.get(row.get('resource_id')) or {
                'id': row.get('resource_id'), 'work_key': row.get('work_key', ''),
                'title': '', 'year': None, 'season': None
            } for row in linked), None)
            candidates = []
            drive = summary.get('drive', '')
            source_url = summary.get('source_url', '')
            task_path = self._migration_path(summary.get('save_path', ''))
            account = accounts.get(summary.get('account', ''), {})
            account_ok = bool(account and account.get('drive_type', 'quark') == drive
                              and account.get('enabled', True) is True)
            directory_candidates = []
            if drive in ('baidu', 'quark') and task_path:
                for folder in folder_rows:
                    if (folder.get('drive') == drive and folder.get('account') == summary.get('account', '')
                            and self._migration_path(folder.get('path', '')) == task_path):
                        directory_candidates.append({
                            'folder_id': folder.get('fid', ''),
                            'folder_name': folder.get('name', ''),
                            'path': task_path,
                            'drive': drive,
                            'account': summary.get('account', ''),
                            'suggested_title': _task_title(summary.get('name', '')) or folder.get('name', ''),
                            'reason': '任务名称与当前目标目录仅生成待确认建议，不会自动创建作品关联',
                            'needs_review': True,
                        })
            for resource in resources:
                if not isinstance(resource, dict) or drive not in ('baidu', 'quark'):
                    continue
                resource_url = resource.get(drive + '_url', '')
                if not source_url or resource_url != source_url:
                    continue
                folder = resource.get(drive + '_folder', '')
                base = settings.get(drive + '_save_path', '')
                expected = ''
                if base:
                    expected = f"{str(base).rstrip('/')}/{folder}" if folder else str(base).rstrip('/') or '/'
                expected_path = self._migration_path(expected)
                path_match = bool(expected_path and task_path == expected_path)
                try:
                    display_title, title_error = self._display_title(resource.get('work_key'), resource.get('title', ''))
                except (ValueError, TypeError, KeyError):
                    display_title, title_error = resource.get('title', ''), ''
                if path_match and account_ok:
                    confidence, reason, review = 'high', '来源链接、账号和默认保存目录均匹配', False
                elif path_match:
                    confidence, reason, review = 'medium', '来源链接和默认保存目录匹配，但账号需要核对', True
                else:
                    confidence, reason, review = 'medium', '来源链接匹配，保存目录与默认目录不同，需要核对', True
                candidates.append({
                    'resource_id': resource.get('id'), 'work_key': resource.get('work_key', ''),
                    'title': resource.get('title', ''), 'display_title': display_title,
                    'title_error': title_error, 'year': resource.get('year'), 'season': resource.get('season'),
                    'drive': drive, 'account': summary.get('account', ''), 'source_url': resource_url,
                    'save_path': task_path, 'expected_path': expected_path,
                    'confidence': confidence, 'reason': reason, 'needs_review': review,
                })
            if linked_resource is not None:
                row = next((item for item in candidates if item.get('resource_id') == linked_resource.get('id')), None)
                association = row or {
                    'resource_id': linked_resource.get('id'), 'work_key': linked_resource.get('work_key', ''),
                    'title': linked_resource.get('title', ''), 'display_title': linked_resource.get('title', ''),
                    'year': linked_resource.get('year'), 'season': linked_resource.get('season'),
                    'drive': drive, 'account': summary.get('account', ''), 'source_url': summary.get('source_url', ''),
                    'save_path': task_path, 'expected_path': '', 'confidence': 'confirmed',
                    'reason': '已有 Binding 关联', 'needs_review': False,
                }
                status, reason = 'linked', '已有 Binding 关联'
                candidates = [association] + [item for item in candidates if item.get('resource_id') != association.get('resource_id')]
            elif len(candidates) == 1 and not candidates[0].get('needs_review'):
                status, reason = 'suggested', candidates[0].get('reason', '唯一可信候选')
            elif candidates:
                status, reason = 'needs_review', ('存在多个候选作品，请人工确认' if len(candidates) > 1
                                                   else candidates[0].get('reason', '需要人工确认'))
                for candidate in candidates:
                    candidate['needs_review'] = True
            elif directory_candidates:
                status, reason = 'needs_review', '已找到匹配的目标目录和任务名建议，请先登记作品后确认关联'
            else:
                status, reason = 'unmatched', ('任务账号、来源或保存目录没有对应的 Binding 作品'
                                               if drive in ('baidu', 'quark') else '任务无法识别网盘类型')
            counts[status] = counts.get(status, 0) + 1
            result.append({**summary, 'status': status, 'reason': reason,
                           'account_verified': account_ok, 'candidates': candidates,
                           'directory_candidates': directory_candidates})
        return {'status': 'ready', 'message': '', 'tasks': result, 'counts': counts}

    def migration_association_confirm(self, payload):
        """Confirm one review row through the existing guarded link endpoint."""
        if not isinstance(payload, dict) or set(payload) != {'resource_id', 'task_index', 'task_key'}:
            raise ValueError('请指定资源和当前转存任务')
        return self.link_resource_task(payload)

    def _resource_submissions(self, work_key):
        with Store(self.core_path) as core:
            cursor = core.db.execute(
                'SELECT service,drive,account,save_path,work_key,source_url FROM resource_submissions WHERE service=? AND work_key=?',
                (self.service_id(), work_key))
            columns = [column[0] for column in cursor.description]
            return [dict(zip(columns, row)) for row in cursor]

    def _sync_catalog_title_for_work(self, service, work_key, title):
        """Project a formal-title edit onto exact confirmed peer directories."""
        if not service or not isinstance(work_key, str) or not work_key or not isinstance(title, str) or not title.strip():
            return []
        folders = self._associated_folders(service, work_key)
        updates = []
        for folder in folders:
            current = self.catalog_titles.metadata(service, folder)
            if current['formal_title'] == title.strip() and current['title_customized']:
                saved = current
            else:
                saved = self.catalog_titles.save(service, folder, title.strip(), current['title_revision'])
            updates.append({'drive': str(folder.drive), 'account': folder.account,
                            'folder_id': folder.folder_id, 'path': folder.path, **saved})
        return updates

    def _queue_integration_repair(self, kind, service, resource_id, work_key, payload):
        """Durably record a local association repair without storing engine data."""
        if (not isinstance(kind, str) or not kind or not isinstance(service, str)
                or not isinstance(resource_id, int) or resource_id < 1
                or not Resources._valid_work_key(work_key) or not isinstance(payload, dict)):
            raise ValueError('关联修复标识不正确')
        encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        with WebStore(self.web_path) as store, store.db:
            store.db.execute('''INSERT INTO integration_repairs
                    (kind,service,resource_id,work_key,payload,status,last_error,updated_at)
                    VALUES (?,?,?,?,?,'pending_core','',strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                    ON CONFLICT(kind,service,resource_id,work_key) DO UPDATE SET
                    payload=excluded.payload,status='pending_core',last_error='',
                    updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')''',
                            (kind, service, resource_id, work_key, encoded))
            row = store.db.execute(
                'SELECT id FROM integration_repairs WHERE kind=? AND service=? AND resource_id=? AND work_key=?',
                (kind, service, resource_id, work_key)).fetchone()
        return row['id']

    def _update_integration_repair(self, repair_id, status, error='', *, attempts=True):
        if status not in ('pending_core', 'pending_links', 'needs_review', 'done'):
            raise ValueError('关联修复状态不正确')
        with WebStore(self.web_path) as store, store.db:
            store.db.execute('''UPDATE integration_repairs SET status=?,last_error=?,
                    attempts=attempts+?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                    WHERE id=?''', (status, error if isinstance(error, str) else '', int(bool(attempts)), repair_id))

    def integration_repairs(self, work_key=None):
        query = '''SELECT id,kind,service,resource_id,work_key,status,attempts,last_error,created_at,updated_at
                   FROM integration_repairs WHERE status<>?'''
        args = ['done']
        if work_key is not None:
            if not Resources._valid_work_key(work_key):
                raise ValueError('作品关联标识不正确')
            query += ' AND work_key=?'
            args.append(work_key)
        query += ' ORDER BY updated_at DESC,id DESC'
        with WebStore(self.web_path) as store:
            return [dict(row) for row in store.db.execute(query, args)]

    def _repair_outcome(self, resource, result, associations, followups):
        if any(item.get('status') in ('reserved', 'unknown', 'failed', 'running')
               for item in result.get('results', [])):
            return 'needs_review', '转存结果尚待核对，未自动重试外部操作'
        scheduled = {item.get('drive') for item in result.get('results', [])
                     if item.get('scheduled') and item.get('status') in ('submitted', 'running')}
        linked = {item.get('drive') for item in associations if item.get('linked')}
        if scheduled - linked:
            return 'needs_review', '已创建追更任务，但任务关联尚未确认，请在作品详情核对'
        if not scheduled or resource.get('season') is None:
            return 'done', ''
        registered = {item.get('drive') for item in followups if item.get('registered')}
        if scheduled - registered:
            return 'needs_review', '追更登记尚未确认，请在作品登记中核对当前任务'
        return 'done', ''

    def _repair_resource_submit(self, repair):
        """Repair only local links for a completed core submission.

        This method never calls add_task or run_tasks. Unknown, reserved, and
        failed core records remain for explicit operator review.
        """
        payload = json.loads(repair['payload']) if repair['payload'] else {}
        try:
            resource = self.resources.get(repair['resource_id'])
        except ValueError:
            self._update_integration_repair(repair['id'], 'needs_review',
                                            '登记记录已移除，关联结果需要人工核对')
            return
        # A repair is scoped to the exact resource snapshot that created it.
        # Resource ids are durable, so checking only the id/work key would let
        # a later edit attach an old submission to a new source or work.
        payload_version = payload.get('resource_version')
        current_version = resource.get('updated_at', '')
        if repair.get('work_key') != resource.get('work_key') or (
                payload_version is not None and payload_version != current_version):
            self._update_integration_repair(repair['id'], 'needs_review',
                                            '登记作品或版本已变化，关联结果需要人工核对')
            return
        with Store(self.core_path) as core:
            cursor = core.db.execute(
                '''SELECT drive,account,save_path,status,scheduled FROM resource_submissions
                   WHERE service=? AND work_key=? ORDER BY drive''', (repair['service'], repair['work_key']))
            columns = [column[0] for column in cursor.description]
            rows = [dict(zip(columns, row)) for row in cursor]
        if payload_version is None and rows:
            self._update_integration_repair(repair['id'], 'needs_review',
                                            '关联记录缺少登记版本，不能安全写入关系')
            return
        expected = set(payload.get('expected_drives', []))
        if not rows:
            if expected:
                self._update_integration_repair(repair['id'], 'pending_core',
                                                '转存核心记录尚未出现，未自动重试外部操作')
            else:
                self._update_integration_repair(repair['id'], 'done', '', attempts=False)
            return
        unresolved = [row for row in rows if row['status'] in ('reserved', 'unknown', 'failed', 'running')]
        if unresolved:
            self._update_integration_repair(repair['id'], 'needs_review',
                                            '转存结果尚待核对，未自动重试外部操作')
            return
        result = {'mode': payload.get('mode', 'once'), 'results': [
            {'drive': row['drive'], 'account': row['account'], 'path': row['save_path'],
             'status': row['status'], 'scheduled': bool(row['scheduled'])}
            for row in rows if row['status'] == 'submitted']}
        try:
            data = self._read_transfer_data()
        except (CasError, OSError, ValueError, KeyError, TypeError):
            self._update_integration_repair(repair['id'], 'pending_links',
                                            '当前转存任务暂时无法读取，稍后会继续核对')
            return
        associations = self._link_submitted_tasks(resource, result, data=data)
        followups = self._register_submitted_followups(resource, result)
        status, error = self._repair_outcome(resource, result, associations, followups)
        self._update_integration_repair(repair['id'], status, error, attempts=status != 'done')

    def repair_integrations(self, service=None, work_key=None):
        """Replay pending local association work after a partial request."""
        current = service or self.service_id()
        query = 'SELECT * FROM integration_repairs WHERE status<>?'
        args = ['done']
        if work_key is not None:
            query += ' AND work_key=?'
            args.append(work_key)
        query += ' ORDER BY updated_at ASC,id ASC'
        with WebStore(self.web_path) as store:
            repairs = [dict(row) for row in store.db.execute(query, args)]
        for repair in repairs:
            if repair['service'] != current or repair['kind'] != 'resource_submit':
                continue
            try:
                self._repair_resource_submit(repair)
            except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                self._update_integration_repair(repair['id'], 'pending_links',
                                                '关联修复暂时未完成，稍后会继续核对')
            except Exception:
                self._update_integration_repair(repair['id'], 'pending_links',
                                                '关联修复暂时未完成，稍后会继续核对')

    def _registration_inventories(self, service, rows):
        return self.owned_sync.inventories(service, rows, self._read_transfer_data())

    def _notification_inventories(self, service, rows):
        return self.owned_sync.inventories(service, rows, self._read_transfer_data(), with_checks=True)

    def _registration_baseline(self, service, rows):
        if service != self.service_id():
            return {}
        self.owned_sync.cycle(resource_ids={row['id'] for row in rows}, force=True)
        return self._registration_inventories(service, rows)

    def _verified_update_links(self, work_key, episodes, subscription):
        service = self.service_id()
        if 'registration_targets' in subscription:
            proofs = []
            for drive, binding in subscription['registration_targets'].items():
                target = binding['target']
                result = self.own_shares.ensure_registered(service, binding, episodes,
                                                           subscription['urls'].get(drive, ''))
                proofs.append({'drive': drive, 'account': target['account'], 'path': target['path'],
                               'instalments': episodes if result['state'] == 'verified' else [], **result})
            return {'drives': proofs}
        rows = self.update_notifications.tracked(service, work_key)
        proofs = []
        for row in rows:
            covered = sorted(set(episodes) & set(row['episodes']))
            if not covered or row['baseline'] is None:
                continue
            result = self.own_shares.ensure(service, row['account'], row['drive'], row['path'],
                covered, row['season'], provided_url=subscription['urls'].get(row['drive'], ''),
                source_url=row['task'].get('shareurl') or row['resource'].get(row['drive'] + '_url', ''))
            proofs.append({'drive': row['drive'], 'account': row['account'], 'path': row['path'],
                           'episodes': covered if result.get('state') == 'verified' else [], **result})
        return {'drives': proofs}

    def _cached_work_links(self, work_key, *, data=None, folders=None, warnings=None, per_folder=False):
        """Project already-cached own links without creating or refreshing shares."""
        service = self.service_id()
        if not service:
            return {}
        try:
            raw = self._read_transfer_data() if data is None else data
            accounts = {(item.get('drive_type', 'quark'), item.get('name')): item
                        for item in raw.get('accounts', []) if isinstance(item, dict)}
            generation = self.catalog_shares.generation()
            result = {}
            for folder in self._associated_folders(service, work_key) if folders is None else folders:
                account = accounts.get((folder.drive.value, folder.account))
                if not account or not account.get('enabled', True):
                    continue
                fingerprint = account_fingerprint(account)
                key = self.catalog_shares.key(service, folder.drive.value, folder.account, fingerprint,
                                               folder.folder_id, folder.path)
                cached = self.catalog_shares.get(key, folder.drive.value, generation=generation)
                if cached:
                    if per_folder:
                        result[(folder.drive.value, folder.account, folder.path)] = cached['url']
                    else:
                        result[folder.drive.value] = cached['url']
            return result
        except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            if warnings is not None:
                warnings.append('已存自有分享暂时无法读取，请到作品仓库核对')
            return {}

    def update_notification_state(self, work_key=None):
        if work_key is not None and (not isinstance(work_key, str) or not Resources._valid_work_key(work_key)):
            raise ValueError('作品关联标识不正确')
        state = self.update_notifications.state(work_key=work_key) if work_key is not None else self.update_notifications.state()
        state['sender_online'] = self.agent_health.state()['online']
        for work in state.get('works', []):
            links = self._cached_work_links(work.get('work_key'))
            if links:
                work['verified_links'] = links
                work['link_source'] = '作品仓库已保存并核实的自有分享'
            else:
                work.setdefault('verified_links', {})
                work.setdefault('link_source', '作品仓库暂无已保存的自有分享')
        for subscription in state.get('subscriptions', []):
            links = self._cached_work_links(subscription.get('work_key'))
            if links:
                subscription['verified_links'] = links
                subscription['link_source'] = '作品仓库已保存并核实的自有分享'
        return state

    def resource_plan(self, payload):
        if not isinstance(payload, dict) or set(payload) != {'id'}:
            raise ValueError('请指定一条资源记录')
        with WebStore(self.web_path) as store:
            settings = {**DEFAULTS, **store.settings()}
        resource = self.resources.get(payload.get('id'))
        linked = self._work_task_candidates(resource)
        return self.resources.plan(payload.get('id'), settings, self.remote.state(self.service_id())['accounts'],
                                   linked_tasks=linked, formal_title=self._display_title(resource['work_key'], resource['title'])[0],
                                   saved_episodes=self._saved_episode_map(resource['work_key']),
                                   confirmed=self._associated_folders(self.service_id(), resource['work_key']))

    def _saved_episode_map(self, work_key):
        """Return verified destination episodes for resource planning.

        Follow-up snapshots are the only safe source for an already-saved
        episode set.  An unavailable or incomplete snapshot is ignored so a
        new resource keeps the engine's normal duplicate handling.
        """
        result = {}
        try:
            state = self.followups.state(work_key=work_key)
        except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            return result
        for row in (*state.get('active', []), *state.get('completed', [])):
            snapshot = row.get('destination_snapshot') or {}
            if not isinstance(snapshot, dict) or snapshot.get('complete') is not True:
                continue
            episodes = row.get('episodes')
            if not isinstance(episodes, list):
                continue
            numbers = {number for number in episodes if type(number) is int and number >= 1}
            if numbers:
                result[(row.get('drive'), row.get('account'), row.get('path'))] = numbers
        return result

    def link_resource_task(self, payload):
        if not isinstance(payload, dict) or set(payload) != {'resource_id', 'task_index', 'task_key'}:
            raise ValueError('请指定资源和当前转存任务')
        identifier, index, key = payload['resource_id'], payload['task_index'], payload['task_key']
        if type(identifier) is not int or type(index) is not int or index < 0 or not isinstance(key, str):
            raise ValueError('资源或任务标识格式不正确')
        resource = self.resources.get(identifier)
        data = self._read_transfer_data()
        tasks = data if isinstance(data, dict) else {'tasklist': []}
        tasklist = tasks.get('tasklist', []) if isinstance(tasks, dict) else []
        if index >= len(tasklist):
            raise ValueError('任务已变化，请刷新后重新选择')
        task = tasklist[index]
        if self.transfer_links.task_key(task) != key:
            raise ValueError('任务已变化，请刷新任务列表后重新选择')
        candidates = self.transfer_links.candidates(resource['work_key'], resource, tasks=tasks,
                                                     folders=self._associated_folders(self.service_id(), resource['work_key']),
                                                     submissions=self._resource_submissions(resource['work_key']))
        selected = next((item for item in candidates if item.get('task_key') == key and item.get('index') == index), None)
        if selected is None:
            raise ValueError('任务来源与作品网盘链接或已确认目录不一致')
        confirmed = self.transfer_links.confirm(identifier, resource['work_key'], task, key)
        with closing(self.resources.connect()) as db, db:
            db.execute('UPDATE registration_owned_sync SET next_check=0 WHERE resource_id=? AND service=?',
                       (identifier, self.service_id()))
        self.registration_sync.owned_wake.set()
        return confirmed

    def work_associations(self, work_key, *, owned_since=None):
        """Read a work's existing evidence; never reconcile, transfer or send."""
        if not isinstance(work_key, str) or not Resources._valid_work_key(work_key):
            raise ValueError('作品关联标识不正确')
        service = self.service_id()
        warnings = []

        def read(section, callback, default):
            try:
                return callback()
            except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                # Remote errors may include private configuration. Only fixed,
                # actionable messages cross this presentation boundary.
                warnings.append(section + '暂时无法读取，请到对应模块核对')
                return default

        def pick(item, fields):
            return {key: item[key] for key in fields if key in item}

        def core_identity():
            with Store(self.core_path) as core:
                row = core.db.execute('SELECT title,season FROM works WHERE key=?', (work_key,)).fetchone()
            return dict(zip(('title', 'season'), row)) if row else {}

        resources = read('资源登记', lambda: self.resources.candidates(work_key), [])
        core_work = read('作品资料', core_identity, {})
        folders = read('作品目录', lambda: self._associated_folders(service, work_key), ())
        saved_tasks = read('历史任务关联', lambda: self.transfer_links.associations(work_key), {}).get('tasks', [])
        follow_state = read('追更进度', lambda: self.followups.state(work_key=work_key), {})
        follow_fields = ('id', 'resource_id', 'work_key', 'title', 'snapshot_title', 'year', 'season', 'drive', 'account',
                         'path', 'status', 'series_completed', 'total_episodes', 'episodes', 'missing_episodes',
                         'managed_pattern', 'message', 'last_checked', 'baseline_ready', 'title_error')
        followups = [pick(item, follow_fields)
                     for item in (*follow_state.get('active', []), *follow_state.get('completed', []))
                     if item.get('work_key') == work_key]
        notices = read('群更新通知', lambda: self.update_notifications.state(work_key=work_key), {})
        repairs = read('关联修复', lambda: self.integration_repairs(work_key), [])
        notice_work = next((item for item in notices.get('works', []) if item.get('work_key') == work_key), {})
        subscriptions = []
        proof_fields = ('drive', 'account', 'path', 'episodes', 'state', 'status', 'url',
                        'reason', 'message', 'verified_at')
        for item in notices.get('subscriptions', []):
            if item.get('work_key') == work_key:
                subscription = pick(item, ('work_key', 'enabled', 'group_ids', 'status', 'message', 'baidu_url', 'quark_url'))
                subscription['drives'] = [pick(row, proof_fields) for row in item.get('drives', [])]
                subscriptions.append(subscription)
        batches = []
        for item in notices.get('batches', []):
            if item.get('work_key') == work_key:
                batch = pick(item, ('id', 'service', 'work_key', 'title', 'episodes', 'instalments', 'status', 'text',
                                    'created_at', 'current_title', 'title_error'))
                batch['jobs'] = [pick(job, ('id', 'group_id', 'title', 'current_title', 'target_name', 'status',
                                           'last_error', 'created_at', 'updated_at', 'title_error'))
                                 for job in item.get('jobs', [])]
                batches.append(batch)

        # Read one current engine snapshot for every candidate and cached share.
        # A removed registration still has exact folder/association evidence.
        data = {'accounts': [], 'tasklist': []}
        task_snapshot = None
        candidates = []
        if resources or folders or saved_tasks or followups:
            task_snapshot = read('当前转存任务', self._read_transfer_data, None)
            data = task_snapshot or data
            submissions = read('转存提交关联', lambda: self._resource_submissions(work_key), [])
            for resource in resources or [{'work_key': work_key}]:
                candidates.extend(read('当前任务关联', lambda: self.transfer_links.candidates(
                    work_key, resource, tasks=data, folders=folders, submissions=submissions), []))
        task_fields = ('index', 'task_index', 'task_key', 'name', 'drive', 'account', 'source_url', 'save_path',
                       'path', 'match_reason', 'needs_review', 'resource_id', 'confirmed_at')
        task_identity = lambda item: (item.get('task_key'), item.get('drive'), item.get('account'), item.get('save_path'))
        deduped = {}
        for item in saved_tasks:
            if item.get('task_key'):
                deduped[task_identity(item)] = {**pick(item, task_fields), 'index': None, 'task_index': None,
                                              'match_reason': 'confirmed_stale', 'needs_review': True}
        current = {}
        for item in candidates:
            if item.get('task_key'):
                key = task_identity(item)
                candidate = pick(item, task_fields)
                candidate['needs_review'] = bool(item.get('needs_review', True)) or bool(current.get(key, {}).get('needs_review'))
                current[key] = candidate
        for key, candidate in current.items():
            deduped[key] = {**deduped.get(key, {}), **candidate}

        metadata = next(iter(resources), None) or core_work or next(iter(followups), None) or notice_work or next(iter(batches), {})
        title = metadata.get('current_title') or metadata.get('title', '')
        if title:
            title, title_error = read('正式片名', lambda: self._display_title(work_key, title), (title, 'unavailable'))
            if title_error:
                warnings.append('正式片名暂无法统一核对，请到作品仓库处理')

        baseline_ready = {(row.get('drive'), row.get('account'), row.get('path')): bool(row.get('baseline_ready'))
                          for row in notice_work.get('drives', [])}
        progress = {}
        for row in followups:
            key = row.get('drive'), row.get('account'), row.get('path')
            ready = row.get('baseline_ready', baseline_ready.get(key, bool(row.get('last_checked'))))
            progress[key] = {**pick(row, ('drive', 'account', 'path', 'total_episodes', 'status', 'message')),
                             'episodes': row.get('episodes', []) if ready else None,
                             'missing_episodes': row.get('missing_episodes', []) if ready else None,
                             'last_checked': row.get('last_checked') if ready else None, 'baseline_ready': ready}
        destinations = [{'drive': folder.drive.value, 'account': folder.account, 'path': folder.path} for folder in folders]
        destinations.extend({'drive': task.get('drive'), 'account': task.get('account'), 'path': task.get('save_path')}
                            for task in deduped.values() if not task.get('needs_review'))
        for target in destinations:
            key = target['drive'], target['account'], target['path']
            progress.setdefault(key, {**target, 'episodes': None, 'missing_episodes': None, 'total_episodes': None,
                                      'last_checked': None, 'baseline_ready': False, 'status': 'untracked',
                                      'message': '未登记追更，尚无实际集数核对记录'})

        resource_fields = ('id', 'title', 'year', 'season', 'baidu_url', 'quark_url', 'source_links',
                           'baidu_save_path', 'quark_save_path', 'baidu_folder', 'quark_folder',
                           'description', 'source_page', 'poster_url', 'created_at', 'updated_at')
        correction_fields = ('series_status', 'latest_episode', 'total_episodes')
        task_links = self._registration_task_links(service, resources, lambda: task_snapshot)
        registration_progress = read('登记追更进度', lambda: self.followups.registration_progress(service, resources), {})
        source_progress = self.registration_sync.project(service, resources)
        owned_progress, lifecycles, checks = self.owned_sync.project_all(service, resources, lambda: task_snapshot, source_progress, with_checks=True, checked_since=owned_since)
        visible_resources = []
        for item in self._resource_target_path_fallback(resources):
            visible = pick(item, resource_fields)
            visible['transfer_tasks'] = task_links.get(item['id'])
            visible['followups'] = registration_progress.get(item['id'], [])
            visible['owned_progress'] = owned_progress.get(item['id'], {})
            visible['owned_verification'] = checks[item['id']]
            visible['lifecycle'] = lifecycles[item['id']]
            if item['id'] in source_progress:
                visible['source_progress'] = source_progress[item['id']]
            visible['corrections'] = pick(item.get('corrections', {}), correction_fields)
            visible['analysis'] = pick(item.get('analysis', {}), ('series_status', 'latest_episode', 'total_episodes',
                'recommendation', 'reason', 'completion_verified', 'evidence', 'corrected', 'basis'))
            if 'corrections' in item.get('analysis', {}):
                visible['analysis']['corrections'] = pick(item['analysis']['corrections'], correction_fields)
            visible_resources.append(visible)
        shares = self._cached_work_links(work_key, data=data, folders=folders,
                                         warnings=warnings, per_folder=True) if folders else {}
        if service != self.service_id():
            raise ValueError('服务连接已变化，请刷新作品详情')
        detail_attention = self._attention_projection(
            followups={'active': followups}, notifications={
                'subscriptions': subscriptions, 'batches': batches},
            repairs=repairs)
        return {'work_key': work_key, 'formal_title': title,
                'identity': {'work_key': work_key, 'formal_title': title, 'season': metadata.get('season')},
                'exists': bool(resources or core_work or folders or deduped or followups or subscriptions or batches or shares or repairs),
                'resources': visible_resources,
                'folders': [{'drive': folder.drive.value, 'account': folder.account,
                             'folder_id': folder.folder_id, 'path': folder.path}
                            for folder in folders],
                'tasks': list(deduped.values()), 'followups': followups, 'progress': list(progress.values()),
                'notifications': {'subscriptions': subscriptions, 'batches': batches},
                'repairs': repairs,
                'shares': [{'drive': drive, 'account': account, 'path': path, 'url': url,
                            'source': 'catalog_cache'}
                           for (drive, account, path), url in shares.items()],
                'warnings': list(dict.fromkeys(warnings)),
                'attention': detail_attention['items'],
                'summary': detail_attention['summary']}

    def followup_tasks(self, resource_id=None):
        """Return task choices, optionally annotated for one exact resource."""
        result = self.followups.tasks()
        if resource_id is None:
            return result
        resource = self.resources.get(resource_id)
        candidates = self._work_task_candidates(resource)
        by_key = {item.get('task_key'): item for item in candidates}
        tasks = []
        for item in result.get('tasks', []):
            candidate = by_key.get(item.get('task_key'))
            tasks.append({**item, **({
                'match_reason': candidate.get('match_reason'),
                'needs_review': candidate.get('needs_review', False),
            } if candidate else {})})
        selected = [item for item in tasks if item.get('task_key') in by_key]
        return {**result, 'tasks': tasks, 'candidates': selected,
                'selected': selected[0] if len(selected) == 1 and not selected[0].get('needs_review') else None,
                'needs_review': any(item.get('needs_review') for item in selected) or len(selected) > 1}

    def resource_submit(self, payload):
        if not isinstance(payload, dict) or set(payload) != {'id'}:
            raise ValueError('请指定一条资源记录')
        with self.remote.lock:
            resource = self.resources.get(payload['id'])
            service = self.service_id()
            with WebStore(self.web_path) as store:
                settings = {**DEFAULTS, **store.settings()}
            accounts = self.remote.state(service)['accounts']
            # Re-read under the submission lock: a stale preview must not add
            # a duplicate task, and reuse on one drive must not block the other.
            linked = self._work_task_candidates(resource)
            saved_episodes = self._saved_episode_map(resource['work_key'])
            confirmed = self._associated_folders(service, resource['work_key'])
            formal_title, _ = self._display_title(resource['work_key'], resource['title'])
            plan = self.resources.plan(resource['id'], settings, accounts, linked_tasks=linked,
                                       saved_episodes=saved_episodes, confirmed=confirmed, formal_title=formal_title)
            if any(item.get('needs_review') for item in linked):
                plan['results'] = []
                plan['followups'] = []
                return plan
            repair_id = self._queue_integration_repair(
                'resource_submit', service, resource['id'], resource['work_key'],
                {'mode': plan['mode'],
                 'resource_version': resource.get('updated_at', ''),
                 'expected_drives': sorted({item['drive'] for item in plan['tasks']})})
            client = CasClient(*self.credentials())
            try:
                with Store(self.core_path) as core:
                    result = self.resources.submit(resource['id'], settings, accounts, core, client,
                        folders=self._all_folders(core, service),
                        confirmed=confirmed,
                        service=service, linked_tasks=linked, run_store=self.transfer_runs,
                        saved_episodes=saved_episodes, formal_title=formal_title)
            except (CasError, OSError, ValueError, sqlite3.Error):
                self._update_integration_repair(repair_id, 'needs_review',
                                                '转存提交尚未完成，未自动重试外部操作')
                raise
            except Exception:
                self._update_integration_repair(repair_id, 'needs_review',
                                                '转存提交尚未完成，未自动重试外部操作')
                raise
            self._update_integration_repair(repair_id, 'pending_links', '', attempts=False)
            try:
                result['associations'] = self._link_submitted_tasks(resource, result)
                result['followups'] = self._register_submitted_followups(resource, result)
                status, error = self._repair_outcome(resource, result, result['associations'], result['followups'])
                self._update_integration_repair(repair_id, status, error, attempts=status != 'done')
            except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                result['associations'] = []
                result['followups'] = []
                self._update_integration_repair(repair_id, 'pending_links',
                                                '关联修复暂时未完成，稍后会继续核对')
            except Exception:
                result['associations'] = []
                result['followups'] = []
                self._update_integration_repair(repair_id, 'pending_links',
                                                '关联修复暂时未完成，稍后会继续核对')
        with WebStore(self.web_path) as store:
            statuses = '、'.join(f"{item['drive']}:{item['status']}" for item in result['results']) or '无可执行网盘'
            store.event('transfer', '资源转存请求：' + statuses)
        return result

    def _link_submitted_tasks(self, resource, result, *, data=None):
        """Persist unique task identities created by a resource submission."""
        reports = []
        try:
            data = self._read_transfer_data() if data is None else data
            tasklist = data.get('tasklist', []) if isinstance(data, dict) else []
        except (CasError, OSError, ValueError, KeyError, TypeError):
            return reports
        accounts = {a.get('name'): a for a in data.get('accounts', [])
                    if isinstance(a, dict)} if isinstance(data, dict) else {}
        canonical_path = lambda value: (re.sub(r'/+', '/', value).rstrip('/') or '/') \
            if isinstance(value, str) else ''
        for item in result.get('results', []):
            status = item.get('status')
            # Only an acknowledged submission (or an explicitly proven reuse)
            # can establish a new local association. Review, blocked, unknown,
            # and failed outcomes must never bind by destination alone.
            reused = bool(item.get('reused') or item.get('reuse_proven'))
            if status != 'submitted' and not (status == 'existing' and reused):
                continue
            drive, account = item.get('drive'), item.get('account')
            path = item.get('path', item.get('save_path', ''))
            source_url = item.get('source_url') or resource.get(f'{drive}_url', '')
            if drive not in ('baidu', 'quark') or not account or not source_url or not path:
                continue
            matches = [task for task in tasklist
                       if task.get('account_name') == account
                       and canonical_path(task.get('savepath', '')) == canonical_path(path)
                       and task.get('shareurl', task.get('share_url', task.get('source_url', ''))) == source_url]
            if len(matches) != 1:
                if len(matches) > 1:
                    reports.append({'drive': drive, 'linked': False, 'reason': '同账号和保存目录存在多个任务，请手动确认'})
                continue
            task = matches[0]
            task_index = tasklist.index(task)
            candidate = self.transfer_links._task_summary(task, task_index, accounts)
            if candidate.get('drive') != drive:
                continue
            # When the submitter supplies an identity, require the same task
            # key/index. Otherwise the complete source/account/path match is
            # the strongest identity available from the legacy engine API.
            expected_key = item.get('task_key')
            expected_index = item.get('task_index')
            if expected_key and self.transfer_links.task_key(task) != expected_key:
                continue
            if expected_index is not None and expected_index != task_index:
                continue
            if (candidate.get('source_url') != source_url
                    or canonical_path(candidate.get('save_path')) != canonical_path(path)
                    or candidate.get('account') != account
                    or candidate.get('drive') != drive):
                continue
            try:
                saved = self.transfer_links.confirm(resource['id'], resource['work_key'], task,
                                                    self.transfer_links.task_key(task))
                reports.append({'drive': drive, 'linked': True, 'task_key': saved['task_key']})
            except (CasError, OSError, ValueError, KeyError, TypeError):
                reports.append({'drive': drive, 'linked': False, 'reason': '任务已创建但关联尚未确认，请在作品登记中核对'})
        return reports

    def _register_submitted_followups(self, resource, result):
        if result['mode'] != 'watch' or not any(item.get('scheduled') or item.get('status') == 'existing'
                                                for item in result['results']):
            return []
        return track_confirmed_tasks(self, resource, CasClient(*self.credentials()))

    def resource_track_existing(self, payload):
        if (not isinstance(payload, dict) or 'id' not in payload
                or set(payload) - {'id', 'task_index', 'task_key', 'series_completed', 'total_episodes'}):
            raise ValueError('请指定一条作品登记')
        target = payload if len(payload) > 1 else None
        if target and (type(target.get('task_index')) is not int or target['task_index'] < 0
                       or not isinstance(target.get('task_key'), str)
                       or not re.fullmatch(r'[a-f0-9]{64}', target['task_key'])):
            raise ValueError('请提供所选任务的索引和指纹')
        with self.remote.lock:
            resource = self.resources.get(payload['id'])
            return {'followups': track_confirmed_tasks(self, resource, CasClient(*self.credentials()), target=target)}

    def save_resource(self, payload):
        selected = None
        if isinstance(payload, dict) and 'selected_task' in payload:
            payload = dict(payload)
            selected = payload.pop('selected_task')
            if (not isinstance(selected, dict) or set(selected) != {'task_index', 'task_key'}
                    or type(selected['task_index']) is not int or selected['task_index'] < 0
                    or not isinstance(selected['task_key'], str)):
                raise ValueError('请选择当前列表中的转存任务')
        with WebStore(self.web_path) as store:
            sources = self.resource_sources(store.settings())
        hosts = set().union(*(resource_discovery.source_hosts(item) for item in sources
            if item.get('enabled') and item.get('url') and item.get('kind', 'html') not in discovery_sources.SERVICE_KINDS))
        # API search evidence can use a cloud share or a public message as its
        # source page. Only allow the exact retained page from a currently
        # configured service identity, never the service's private hostname.
        page = payload.get('source_page') if isinstance(payload, dict) else None
        if page:
            with closing(sqlite3.connect(self.web_path, timeout=10)) as db:
                for source in sources:
                    if not source.get('enabled') or source.get('kind') not in discovery_sources.SERVICE_KINDS:
                        continue
                    identity = [source['kind'], source['url'].rstrip('/'), source.get('username', '')]
                    for (evidence,) in db.execute('SELECT evidence FROM resource_candidate_evidence WHERE source_id=? AND source_url=?', (source['id'], page)):
                        if json.loads(evidence).get('source_identity') == identity:
                            hosts.add(urlsplit(resource_discovery._url(page)).hostname)
        stable_key = None
        if isinstance(payload, dict) and payload.get('id') is None:
            stable_key = self._catalog_work_key(payload.get('title'), payload.get('year'), payload.get('season'))
        with self.remote.lock:
            if isinstance(payload, dict) and payload.get('id') is not None:
                with self.followups.lock, closing(self.resources.connect()) as db, db:
                    db.execute('BEGIN IMMEDIATE')
                    previous = self.resources.get(payload['id'])
                    result = self.resources.save(payload, hosts, work_key=stable_key, db=db)
                    retire_removed_sources(db, self.service_id(), previous, result, lambda: CasClient(*self.credentials()))
            else:
                result = self.resources.save(payload, hosts, work_key=stable_key)
            result['followups'] = []
            self._sync_catalog_title_for_work(self.service_id(), result['work_key'], result['title'])
            try:
                if selected:
                    self.link_resource_task({'resource_id': result['id'], **selected})
                with WebStore(self.web_path) as store:
                    settings = {**DEFAULTS, **store.settings()}
                client = CasClient(*self.credentials())
                result['registration_tasks'] = register_tasks(self, result, settings, client)
            except (CasError, OSError, ValueError, sqlite3.Error):
                result['registration_tasks'] = {'items': [
                    {'drive': drive.value, 'status': 'review',
                     'reason': '请刷新并核对所选转存任务后重新保存' if selected else '请核对转存服务连接、账号和作品目录后重新保存'}
                    for drive in Drive if result.get(drive.value + '_url')]}
            else:
                selected = {item['task_key']: item['drive'] for item in result['registration_tasks']['items']
                            if item.get('task_key') and item['status'] in ('created', 'existing')}
                result['followups'] = track_confirmed_tasks(self, result, client, selected=selected)
            self.registration_sync.wake.set()
            self.registration_sync.owned_wake.set()
            return result

    def _registration_task_links(self, service, rows, read_data):
        try:
            links = self.transfer_links.current_for_resources(service, rows, read_data)
            return links if self.service_id() == service else {}
        except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            return {}

    def transfer_task_titles(self):
        """Resolve titles and same-drive fallback choices from one live task snapshot."""
        service = self.service_id()
        current = cache(self._read_transfer_data)
        with closing(sqlite3.connect(self.web_path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            rows = [Resources._row(row) for row in db.execute("""SELECT DISTINCT r.*
                FROM transfer_task_links l JOIN discovered_resources r ON r.id=l.resource_id
                  AND json_extract(r.payload,'$.work_key')=l.work_key
                WHERE l.service=? AND r.deleted_at IS NULL""", (service,))]
            links = self._registration_task_links(service, rows, current)
            owners = {}
            titles = {}
            for row in rows:
                for task in (links.get(row['id']) or {}).get('tasks', []):
                    owners.setdefault(task['task_key'], set()).add((row['work_key'], row['title']))
            result = {}
            for key, candidates in owners.items():
                if len({work for work, _ in candidates}) != 1:
                    continue
                names = set()
                for work, fallback in candidates:
                    if (work, fallback) not in titles:
                        titles[work, fallback] = self._display_title(work, fallback, db=db)
                    title, error = titles[work, fallback]
                    if error or not title:
                        break
                    names.add(title)
                else:
                    if len(names) == 1:
                        result[key] = names.pop()
        groups = self._transfer_source_groups(service, rows, links, current)
        if self.service_id() != service:
            return {'titles': {}, 'source_groups': {}}
        reviews = pending_transfers(self, service, current)
        for item in reviews:
            item['title'] = result.get(item['task_key'], item['title'])
        if self.service_id() != service:
            return {'titles': {}, 'source_groups': {}, 'pending_transfers': []}
        return {'titles': result, 'source_groups': groups, 'pending_transfers': reviews}

    def _transfer_source_groups(self, service, registrations, links, current):
        orders = set()
        for row in registrations:
            confirmed = links.get(row['id'], {}).get('tasks', ())
            for drive in ('baidu', 'quark'):
                count = len({source['url'] for source in ordered_drive_sources(row, drive)})
                if count < 2:
                    continue
                ranked = sorted((task['source_priority'], task['task_key']) for task in confirmed
                                if task['drive'] == drive and 'source_priority' in task)
                if [rank for rank, _ in ranked] == list(range(1, count + 1)):
                    orders.add(tuple(key for _, key in ranked))
        if not orders:
            return {}
        expected = {key for order in orders for key in order}
        data = current()
        verified = {}
        for task in data['tasklist']:
            key = self.transfer_links.task_key(task)
            if key not in expected:
                continue
            try:
                scope = registration_run_scope(task, data, db_path=self.web_path, service=service, read_live=current)
            except RegistrationRunUnverified:
                continue
            if scope:
                verified[key] = scope['source_task_order']
        groups = {}
        for order in orders:
            if all(verified.get(key) == order for key in order):
                for priority, key in enumerate(order, start=1):
                    groups[key] = {'priority': priority, 'task_keys': list(order)}
        return groups

    def _registration_page(self, search, page):
        if not isinstance(search, str) or len(search) > 200 or type(page) is not int or not 1 <= page <= 100000:
            raise ValueError('资源查询参数不正确')
        rows = self.resources.all()
        for item in rows:
            item['snapshot_title'] = item['title']
            item['display_title'], error = self._display_title(item.get('work_key'), item['title'])
            if error:
                item['title_error'] = error
        query = search.casefold()
        matched = [item for item in rows if query in item['title'].casefold()
                   or query in item['display_title'].casefold()]
        start = (page - 1) * 20
        return matched[start:start + 20], len(matched)

    def refresh_registration_owned(self, payload):
        if not isinstance(payload, dict):
            raise ValueError('刷新登记参数不正确')
        if set(payload) == {'work_key'}:
            work = payload['work_key']
            if not isinstance(work, str) or not Resources._valid_work_key(work):
                raise ValueError('作品关联标识不正确')
            rows = self.resources.candidates(work)
        elif set(payload) == {'search', 'page'}:
            rows, _ = self._registration_page(payload['search'], payload['page'])
        else:
            raise ValueError('请指定要刷新的登记列表')
        service = self.service_id()
        if rows and not service:
            raise ValueError('网盘服务未连接，本次无法核实已存进度')
        since = time.time()
        if rows:
            self.owned_sync.cycle(resource_ids={row['id'] for row in rows}, force=True)
        if self.service_id() != service:
            raise ValueError('核对期间网盘服务连接已变化，请重新刷新目录')
        if 'work_key' in payload:
            return self.work_associations(payload['work_key'], owned_since=since)
        return self.resource_list(payload['search'], payload['page'], owned_since=since)

    def resource_list(self, search='', page=1, *, owned_since=None):
        items, total = self._registration_page(search, page)
        service = self.service_id()

        @cache
        def current_tasks():
            try:
                return self._read_transfer_data()
            except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                return None

        links = self._registration_task_links(service, items, current_tasks)
        progress = self.followups.registration_progress(service, items)
        source_progress = self.registration_sync.project(service, items)
        owned_progress, lifecycles, checks = self.owned_sync.project_all(service, items, current_tasks, source_progress, with_checks=True, checked_since=owned_since)
        if self.service_id() != service:
            raise ValueError('服务连接已变化，请刷新作品登记')
        items = self._resource_target_path_fallback(items)
        for item in items:
            item['transfer_tasks'] = links.get(item['id'])
            item['followups'] = progress.get(item['id'], [])
            item['owned_progress'] = owned_progress.get(item['id'], {})
            item['owned_verification'] = checks[item['id']]
            item['lifecycle'] = lifecycles[item['id']]
            if item['id'] in source_progress:
                item['source_progress'] = source_progress[item['id']]
        return {'items': items, 'total': total, 'page': page, 'page_size': 20}

    def resource_titles(self):
        return registration_titles(self)

    def resource_prefill(self, title):
        return registration_prefill(self, title)

    def delete_resource(self, payload):
        if not isinstance(payload, dict) or set(payload) != {'id'}:
            raise ValueError('请指定一条已登记作品记录')
        with self.update_notifications.lock, self.remote.lock, self.followups.lock, closing(self.resources.connect()) as db, db:
            resource = self.resources.get(payload['id'])
            service = self.service_id()
            db.execute('BEGIN IMMEDIATE')
            retire_tasks(db, service, resource, lambda: CasClient(*self.credentials()))
            result = self.resources.delete(resource['id'], db=db)
            stop_delivery(db, resource)
        with WebStore(self.web_path) as store:
            store.event('resource', '已删除作品登记记录')
        return result

    def discover_resource(self, action, payload):
        fields = {'search': {'source_id', 'keyword'}, 'inspect': {'source_id', 'url'},
                  'parse': {'source_id', 'url', 'content'}}
        if action == 'search':
            if (not isinstance(payload, dict) or 'keyword' not in payload
                    or set(payload) - {'source_id', 'source_ids', 'keyword', 'page'}
                    or ('source_id' in payload) == ('source_ids' in payload)):
                raise ValueError('资源读取参数不正确')
            page = payload.get('page', 1)
            if type(page) is not int or not 1 <= page <= resource_discovery.MAX_SEARCH_PAGE:
                raise ValueError(f'页码必须是 1–{resource_discovery.MAX_SEARCH_PAGE} 的整数')
        elif action not in fields or not isinstance(payload, dict) or set(payload) != fields[action]:
            raise ValueError('资源读取参数不正确')
        sources = self._discovery_sources()
        if action == 'search':
            identifiers = payload.get('source_ids', [payload.get('source_id')])
            if (not isinstance(identifiers, list) or not 1 <= len(identifiers) <= 20
                    or any(not isinstance(value, str) or not value for value in identifiers)
                    or len(set(identifiers)) != len(identifiers)):
                raise ValueError('请选择 1–20 个不重复的资源来源')
            selected = [next((row for row in sources if row['id'] == identifier and row['enabled']), None)
                        for identifier in identifiers]
            if any(row is None for row in selected):
                raise ValueError('请选择已启用的资源来源')
            result = self.discovery.search(selected, payload['keyword'], page=page,
                                           raise_single_error='source_id' in payload)
            # Legacy readers also use these fields on the single-source response.
            result['keyword'] = payload['keyword'].strip()
            result['blocked'] = False
            if 'source_id' in payload:
                result.update(source_id=selected[0]['id'], source_name=selected[0]['name'])
            self._discovery_display_titles(result['items'])
            return result
        source = next((row for row in sources if row['id'] == payload['source_id'] and row['enabled']), None)
        if not source:
            raise ValueError('请选择已启用的资源来源')
        if action == 'inspect':
            if source.get('kind') == 'telegram':
                from .telegram_discovery import inspect
                result = inspect(source, payload['url'])
            elif source.get('kind') in discovery_sources.SERVICE_KINDS:
                raise ValueError('搜索服务候选请使用候选回填入口')
            else:
                result = resource_discovery.inspect(source, payload['url'])
        else:
            if source.get('kind') not in ('html', 'rss', None):
                raise ValueError('此来源请通过搜索候选回填')
            result = resource_discovery.parse_paste(source, payload['content'], payload['url'])
        self.discovery.remember_detail(source, result)
        return result

    def check_resource_source(self, payload):
        if not isinstance(payload, dict) or set(payload) not in ({'source_id'}, {'source'}):
            raise ValueError('请选择一个资源来源')
        sources = self._discovery_sources()
        if 'source' in payload:
            source = self._validated_source(payload['source'])
            with WebStore(self.web_path) as store:
                secrets = store.settings().get(discovery_sources.SECRET_SETTING, {})
            secret = discovery_sources.merge_secret(source, payload['source'], secrets.get(source['id']))
            source = discovery_sources.runtime_source(source, secret)
        else:
            if not isinstance(payload['source_id'], str):
                raise ValueError('请选择一个资源来源')
            source = next((row for row in sources if row['id'] == payload['source_id'] and row['enabled']), None)
        if not source:
            raise ValueError('请选择已启用的资源来源')
        return self.discovery.check_source(source, persist=True, saved_sources=sources)

    def discovery_candidates(self, search='', drive='', status='', page=1):
        result = self.discovery.candidates(search=search, drive=drive, status=status, page=page)
        self._discovery_display_titles(result['items'])
        return result

    def _discovery_display_titles(self, items):
        for item in items:
            association = item.get('association', {})
            choices = association.get('matches', []) if association.get('ambiguous') else [association]
            for choice in choices:
                if choice.get('work_key'):
                    choice['title'], _ = self._display_title(choice['work_key'], choice.get('title', ''))

    def discovery_candidate_status(self, payload):
        if not isinstance(payload, dict) or set(payload) != {'id', 'status'}:
            raise ValueError('候选状态参数不正确')
        result = self.discovery.set_status(payload['id'], payload['status'])
        self._discovery_display_titles([result])
        return result

    def resource_source_health(self):
        sources = self._discovery_sources()
        return self.discovery.health(sources)

    @staticmethod
    def _validated_source(item, *, default_id=''):
        return discovery_sources.validate_source(item, default_id=default_id)

    def _discovery_sources(self):
        with WebStore(self.web_path) as store:
            saved = store.settings()
        secrets = saved.get(discovery_sources.SECRET_SETTING, {})
        return [discovery_sources.runtime_source(row, secrets.get(row['id']))
                for row in self.resource_sources(saved)]

    def prefill_discovery_candidate(self, payload):
        if (not isinstance(payload, dict) or set(payload) != {'id'}
                or type(payload['id']) is not int or payload['id'] < 1):
            raise ValueError('请指定有效的候选记录')
        return self.discovery.prefill(payload['id'], self._discovery_sources())

    def service_id(self):
        return service_identity(*self.credentials())

    @staticmethod
    def _attention_projection(*, transfers=(), transfer_runs=(), engine_runs=(), delivery=(), followups=None,
                               notifications=None, remote=None, sender=None,
                               repairs=(), xiaohongshu=None, read_errors=()):
        """Build a redacted, cross-module operator queue.

        This is an additive projection. The source module fields remain the
        authority and no credentials, raw task dictionaries, or paths are
        copied into this view.
        """
        items = []

        def add(domain, code, message, *, severity='warning', work_key=None,
                item_id=None, action='review', title=None, path=None):
            row = {'domain': domain, 'code': code, 'severity': severity,
                   'message': str(message)[:240], 'action': action}
            row['title'] = title or {
                'transfer': '转存任务需要处理', 'delivery': '群消息需要处理',
                'followup': '追更任务需要处理', 'notification': '更新通知需要处理',
                'remote': '网盘同步需要处理', 'sender': '消息执行端需要处理',
                'xiaohongshu': '小红书连接需要处理', 'repair': '关联修复需要处理',
            }.get(domain, '工作状态需要处理')
            row['path'] = path or {
                'transfer': 'transfer/tasks', 'delivery': 'delivery/queue',
                'followup': 'resources/register', 'notification': 'updates/settings',
                'remote': 'catalog', 'sender': 'groups/connections',
                'xiaohongshu': 'groups/connections', 'repair': 'resources/register',
            }.get(domain, 'history')
            if isinstance(work_key, str) and work_key:
                row['work_key'] = work_key
            if type(item_id) is int and item_id > 0:
                row['id'] = item_id
            items.append(row)

        for row in transfers or ():
            status = row.get('status')
            if status in ('failed', 'unknown', 'needs_review', 'aborted'):
                add('transfer', status, row.get('error_message') or '转存结果需要核对',
                    severity='bad', work_key=row.get('work_key'),
                    action='reconcile' if status == 'unknown' else 'review')
        for row in transfer_runs or ():
            status = row.get('status')
            if status in ('failed', 'unknown', 'needs_review', 'aborted'):
                add('transfer', status, row.get('error_message') or '转存运行结果需要核对',
                    severity='bad', work_key=row.get('work_key'), item_id=row.get('id'),
                    action='reconcile' if status in ('unknown', 'aborted') else 'review',
                    title={'failed': '转存执行失败', 'unknown': '转存结果待核对',
                           'needs_review': '转存任务需要核对', 'aborted': '转存运行已中断'}.get(status))
        for row in engine_runs or ():
            status = row.get('status')
            if status in ('failed', 'unknown', 'waiting_verification', 'partial_failed'):
                recoverable = status in ('unknown', 'waiting_verification')
                add('transfer', f'engine_{status}', row.get('error_message') or '转存运行结果需要核对',
                    severity='warning' if recoverable else 'bad', item_id=row.get('id'),
                    action='check' if status == 'waiting_verification' else ('reconcile' if recoverable else 'review'),
                    title={'failed': '转存执行失败', 'unknown': '转存结果待核对',
                           'waiting_verification': '转存前置核验未完成',
                           'partial_failed': '部分转存任务失败'}.get(status))
        for row in delivery or ():
            status = row.get('status')
            if status in ('failed', 'unknown'):
                add('delivery', status, row.get('last_error') or '群消息结果需要核对',
                    severity='bad', work_key=row.get('work_key'),
                    item_id=row.get('id'), action='reconcile' if status == 'unknown' else 'retry')

        for row in (followups or {}).get('active', []) if isinstance(followups, dict) else ():
            status = row.get('status')
            if status in ('needs_review', 'auth_required', 'waiting_source'):
                add('followup', status, row.get('message') or '追更需要处理',
                    severity='bad' if status != 'waiting_source' else 'warning',
                    work_key=row.get('work_key'),
                    action={'waiting_source': 'search_source', 'auth_required': 'reconnect'}.get(status, 'review'))

        if isinstance(notifications, dict):
            for row in notifications.get('subscriptions', []):
                if row.get('status') in ('needs_review', 'unknown', 'waiting_verification'):
                    status = row.get('status')
                    add('notification', status, row.get('message') or '更新通知需要核对',
                        severity='bad' if status in ('needs_review', 'unknown') else 'warning',
                        work_key=row.get('work_key'),
                        action='reconcile' if status == 'unknown' else 'check')
            for row in notifications.get('batches', []):
                if row.get('status') in ('failed', 'unknown'):
                    add('notification', row['status'], '更新通知批次结果需要核对',
                        severity='bad', work_key=row.get('work_key'), item_id=row.get('id'),
                        action='reconcile' if row['status'] == 'unknown' else 'review')

        for row in (remote or {}).get('accounts', []) if isinstance(remote, dict) else ():
            status = row.get('status')
            if status in ('failed', 'auth_required', 'partial', 'blocked', 'error'):
                add('remote', status, row.get('message') or '网盘同步需要处理',
                    severity='bad' if status in ('failed', 'auth_required', 'error') else 'warning',
                    action='reconnect' if status == 'auth_required' else 'retry')
        if isinstance(sender, dict) and sender.get('paired') and not sender.get('online'):
            add('sender', 'offline', 'Windows 群消息执行端离线，待发任务不会自动发送',
                severity='bad', action='reconnect')
        if isinstance(xiaohongshu, dict) and xiaohongshu.get('status') in ('expired', 'agent_offline', 'stale'):
            add('xiaohongshu', xiaohongshu['status'], xiaohongshu.get('message') or '小红书连接需要处理',
                severity='bad', action='reconnect')
        for row in repairs or ():
            if row.get('status') not in ('done', None):
                add('repair', row.get('status', 'pending'), row.get('last_error') or '关联修复待核对',
                    severity='bad', work_key=row.get('work_key'), item_id=row.get('id'), action='review')

        # An empty fallback is not equivalent to an empty module. Keep a
        # visible operator item when a projection failed so the dashboard
        # cannot report a false clean state during a partial outage.
        for error in read_errors or ():
            if not isinstance(error, dict):
                continue
            module = error.get('module') if isinstance(error.get('module'), str) else 'state'
            message = error.get('message') if isinstance(error.get('message'), str) else '部分工作状态暂时无法读取'
            add('state', f'{module}_read_failed', message, severity='bad', action='check',
                title='部分工作状态无法读取', path='history')

        by_domain, by_severity = {}, {}
        for row in items:
            by_domain[row['domain']] = by_domain.get(row['domain'], 0) + 1
            by_severity[row['severity']] = by_severity.get(row['severity'], 0) + 1
        has_bad = bool(by_severity.get('bad'))
        return {'items': items, 'summary': {'total': len(items), 'by_domain': by_domain,
                                             'by_severity': by_severity, 'has_bad': has_bad,
                                             'has_blockers': has_bad}}

    def credentials(self):
        if self.engine:
            return self.engine.base, self.engine.token
        # This read may be used while a notification owns the SQLite write
        # reservation. Opening WebStore would run schema migrations and try to
        # acquire a second write lock on the same database.
        with closing(sqlite3.connect(self.web_path, timeout=10)) as db:
            saved = {key: json.loads(value) for key, value in db.execute(
                "SELECT key,value FROM settings WHERE key IN ('cas_base_url','cas_token')")}
        return (saved.get("cas_base_url", os.getenv("CAS_BASE_URL", "")),
                saved.get("cas_token", os.getenv("CAS_TOKEN", "")))

    def state(self):
        service = self.service_id()
        with WebStore(self.web_path) as store:
            # Read the current folder identities from the same local snapshot
            # used for the dashboard. Calling RemoteLibrary.folders() here
            # would acquire the service lock and duplicate the remote read.
            remote_ids = {tuple(row) for row in store.db.execute(
                """SELECT f.drive,f.account,f.fid FROM remote_folders f
                   JOIN remote_accounts a ON a.service=f.service AND a.drive=f.drive
                     AND a.account=f.account AND a.account_fingerprint=f.account_fingerprint
                   WHERE f.service=? AND a.present=1 AND a.enabled=1 AND a.linked=1""", (service,))}
            saved = store.settings()
            settings = {key: saved.get(key, default) for key, default in DEFAULTS.items()}
            settings["resource_sources"] = self.resource_sources(saved)
            settings["cas_base_url"], token = self.credentials()
            settings["cas_token_configured"] = bool(token)
            schema = {"web_store": {"current": WEB_SCHEMA_VERSION, "applied": store.schema_versions()}}
            # The database keeps ``groups.identifier`` for schema and queue
            # compatibility.  XHS has no user-facing identifier, so do not
            # expose that internal value through the management API.
            groups = [self._public_group(group) for group in store.groups()]
            for group in groups:
                # A platform login is not proof of delivery to this particular target.
                latest = store.db.execute('''SELECT id,status,updated_at FROM delivery_jobs
                    WHERE group_id=? AND target_channel=? AND target_name=? AND target_subchannel=?
                    AND (target_channel='xiaohongshu' OR target_identifier=?) ORDER BY id DESC LIMIT 1''',
                    (group['id'], group['channel'], group['name'], group['subchannel'], group.get('identifier'))).fetchone()
                if latest:
                    group['last_delivery'] = dict(latest)
            activity = [dict(row) for row in store.db.execute("SELECT * FROM activity ORDER BY id DESC LIMIT 100")]
            probe = saved.get("last_probe")
            qq_last_sent_at = store.db.execute(
                "SELECT MAX(updated_at) FROM delivery_jobs WHERE target_channel='qq' AND status='sent'"
            ).fetchone()[0]
            confirmed_remote = sum(tuple(row) in remote_ids for row in store.db.execute(
                "SELECT drive,account,fid FROM remote_links WHERE service=?", (service,)))
        with Store(self.core_path) as core:
            counts = {name: core.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                      for name, table in (("works", "works"), ("confirmed", "work_folders"), ("transfers", "transfers"))}
            imported_ids = set(core.db.execute("SELECT drive,account,folder_id FROM folders"))
            counts['folders'] = len(imported_ids | remote_ids)
            counts['confirmed'] += confirmed_remote
            transfer_rows = core.db.execute(
                "SELECT w.key,w.title,t.drive,t.account,t.save_path,t.status FROM transfers t JOIN works w ON w.key=t.work_key ORDER BY t.rowid DESC LIMIT 100").fetchall()
        # Resolving titles opens its own stores. Finish the history query first.
        transfers = []
        for row in transfer_rows:
            item = dict(zip(("work_key", "title", "drive", "account", "save_path", "status"), row))
            item['snapshot_title'] = item['title']
            item['display_title'], error = self._display_title(item['work_key'], item['title'])
            if error:
                item['title_error'] = error
            transfers.append(item)
        read_status = {}
        read_errors = []

        def read_projection(module, reader, fallback, exceptions):
            try:
                value = reader()
                read_status[module] = 'ok'
                return value
            except exceptions:
                read_status[module] = 'error'
                read_errors.append({'module': module, 'message': '部分工作状态暂时无法读取'})
                return fallback

        try:
            remote = self.remote.state(service)
            read_status['remote'] = 'ok'
        except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            read_status['remote'] = 'error'
            read_errors.append({'module': 'remote', 'message': '网盘状态暂时无法读取'})
            remote = {'accounts': [], 'tasks': [], 'active': False,
                      'read_error': '网盘状态暂时无法读取'}
        repairs = read_projection('repairs', self.integration_repairs, [],
                                  (OSError, ValueError, TypeError, sqlite3.Error))
        xhs_state = read_projection(
            'xiaohongshu', self.xiaohongshu.state,
            {'status': 'not_checked', 'ready': False, 'message': '小红书连接状态暂时无法读取'},
            (OSError, ValueError, TypeError, sqlite3.Error))
        delivery_rows = read_projection('delivery', lambda: self.deliveries.list(('unknown', 'failed')), [],
                                        (OSError, sqlite3.Error, ValueError))
        transfer_run_rows = read_projection(
            'transfer_runs', lambda: self.transfer_runs.list(limit=100), [],
            (OSError, sqlite3.Error, ValueError))
        engine_run_rows = read_projection(
            'engine_runs', lambda: self.engine_runs.list(limit=100), [],
            (OSError, sqlite3.Error, ValueError))
        followup_state = read_projection(
            'followups', self.followups.state, {},
            (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error))
        notification_state = read_projection(
            'notifications', self.update_notifications.state, {},
            (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error))
        sender_state = {"paired": bool(saved.get("sender_token_hash")),
                        "qq_last_sent_at": qq_last_sent_at, **self.agent_health.state()}
        attention = self._attention_projection(
            transfers=transfers, transfer_runs=transfer_run_rows, engine_runs=engine_run_rows,
            delivery=delivery_rows, followups=followup_state,
            notifications=notification_state, remote=remote, sender=sender_state,
            repairs=repairs, xiaohongshu=xhs_state, read_errors=read_errors)
        return {"settings": settings, "account": {"username": saved.get("admin_username", "admin")}, "groups": groups, "counts": counts, "activity": activity, "remote": remote, "integration_repairs": repairs, "schema": schema,
                "engine": {"bundled": self.engine is not None, "version": "v0.8.18" if self.engine else None},
                "transfers": transfers, "transfer_runs": transfer_run_rows,
                "engine_runs": engine_run_rows,
                "probe": probe, "xiaohongshu": xhs_state,
                "sender_agent": sender_state, "attention": attention['items'], "summary": attention['summary'],
                "read_status": {**read_status, 'errors': read_errors},
                "capabilities": {"group_sending": True, "qq_group_text_sending": True, "qq_channel_sending": False,
                                 "xiaohongshu_group_sending": True, "xiaohongshu_group_text_calibrated": bool(xhs_state.get('ready')),
                                 "xiaohongshu_update_notification_enabled": True, "daily_selection": True, "remote_scan": True, "note_publishing": False,
                                 "resource_progress": True, "resource_search": True, "transfer_drafts": True, "resource_transfer_submission": True,
                                 "followup_management": True, "delivery_queue": True, "update_notifications": True}}

    @staticmethod
    def _public_group(group):
        """Return a group representation safe for the browser API.

        QQ targets still expose their identifier because it is the value used
        to locate a desktop group.  XHS targets are located by their name and
        keep the database identifier only as an internal compatibility value.
        """
        result = dict(group)
        if result.get("channel") == "xiaohongshu":
            result.pop("identifier", None)
        return result

    @staticmethod
    def resource_sources(saved):
        raw = saved.get("resource_sources")
        if raw is None:
            return [dict(item) for item in DEFAULT_RESOURCE_SOURCES]
        if not isinstance(raw, list):
            return [dict(item) for item in DEFAULT_RESOURCE_SOURCES]
        result = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            row.setdefault('kind', 'html')
            result.append(row)
        secrets = saved.get(discovery_sources.SECRET_SETTING, {})
        return [discovery_sources.public_source(row, secrets.get(row['id'])) for row in result] or [dict(item) for item in DEFAULT_RESOURCE_SOURCES]

    def save_sources(self, payload):
        sources = payload.get("sources") if isinstance(payload, dict) else None
        if not isinstance(sources, list) or not 1 <= len(sources) <= 20:
            raise ValueError("至少保留一个资源来源，最多配置 20 个")
        result, private, seen = [], {}, set()
        with self.remote.lock, WebStore(self.web_path) as store:
            previous = store.settings().get(discovery_sources.SECRET_SETTING, {})
            for item in sources:
                row = self._validated_source(item, default_id=f'source-{len(result) + 1}')
                slug = row['id']
                if slug in seen:
                    raise ValueError("资源来源标识不能重复")
                seen.add(slug)
                if row['kind'] in discovery_sources.SERVICE_KINDS:
                    private[slug] = discovery_sources.merge_secret(row, item, previous.get(slug))
                result.append(row)
            store.update({"resource_sources": result, discovery_sources.SECRET_SETTING: private})
            store.event("settings", "已更新资源来源方向")
        return {"sources": [discovery_sources.public_source(row, private.get(row['id'])) for row in result]}

    def save_settings(self, payload):
        allowed = set(DEFAULTS) | {"cas_token", "clear_cas_token"}
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise ValueError("配置字段不支持")
        if self.engine and ((payload.get('cas_base_url') and payload['cas_base_url'].rstrip('/') != self.engine.base) or payload.get('cas_token') or payload.get('clear_cas_token')):
            raise ValueError('内置转存引擎自动连接，无需修改服务地址或令牌')
        values = {}
        for key, value in payload.items():
            if key == "clear_cas_token":
                if type(value) is not bool:
                    raise ValueError("清除令牌选项格式不正确")
                continue
            if not isinstance(value, str) or len(value) > 10000:
                raise ValueError("配置必须是文本，且不能超过 10000 字")
            value = value.strip()
            if key == "cas_base_url" and value:
                parsed = urlsplit(value)
                if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                    raise ValueError("转存服务地址必须是没有账号密码、查询参数的 HTTP(S) 地址")
            if key.endswith("save_path") and (not value.startswith("/") or ".." in value.split("/")):
                raise ValueError("保存目录必须以 / 开头，不能包含上级跳转")
            if key == "message_template":
                validate_template(value)
            if key != "cas_token" or value:
                values[key] = value
        if payload.get("clear_cas_token"):
            values["cas_token"] = ""
        with self.remote.lock, WebStore(self.web_path) as store:
            old_base, old_token = self.credentials()
            changed = values.get('cas_base_url', old_base).rstrip('/') != old_base.rstrip('/') or values.get('cas_token', old_token) != old_token
            if changed:
                values["last_probe"] = None
            store.update(values)
            store.event("settings", "已更新后台配置")
        return {"saved": True}

    def save_group(self, payload):
        channel = payload.get("channel")
        name = payload.get("name")
        identifier = payload.get("identifier", "")
        subchannel = payload.get('subchannel', '')
        if channel not in ("qq", "qq_channel", "xiaohongshu") or not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise ValueError("请选择 QQ 群、QQ 频道或小红书群，并填写目标名称")
        if channel == "xiaohongshu":
            # 小红书没有可供用户填写的稳定群标识。保留数据库列以兼容旧
            # 版本，但用群名称作为内部唯一键和队列快照。
            identifier = name
        elif not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 200:
            raise ValueError("QQ 群和 QQ 频道必须填写目标标识")
        if not isinstance(subchannel, str) or len(subchannel) > 200 or (channel == 'qq_channel' and not subchannel.strip()) or (channel != 'qq_channel' and subchannel):
            raise ValueError('QQ 频道必须填写子频道，其他目标不应填写子频道')
        enabled = payload.get("enabled", True)
        group_id = payload.get("id")
        if type(enabled) is not bool or (group_id is not None and type(group_id) is not int):
            raise ValueError("群配置格式不正确")
        with WebStore(self.web_path) as store:
            try:
                with store.db:
                    store.db.execute('BEGIN IMMEDIATE')
                    if group_id is not None:
                        previous = store.db.execute('SELECT * FROM groups WHERE id=?', (group_id,)).fetchone()
                        changed = previous and (previous['channel'] != channel or
                            (previous['name'] != name.strip() if channel == 'xiaohongshu' else
                             previous['identifier'] != identifier.strip()))
                        if changed and any(group_id in json.loads(row[0]) for row in store.db.execute(
                                'SELECT group_ids FROM update_subscriptions WHERE enabled=1')):
                            raise ValueError('此群仍在接收作品通知，请先在更新通知中移除该目标或暂停相关通知，再修改发送目标')
                    if channel == "xiaohongshu":
                        duplicate = store.db.execute(
                            "SELECT 1 FROM groups WHERE channel=? AND name=? AND (? IS NULL OR id != ?)",
                            (channel, name.strip(), group_id, group_id),
                        ).fetchone()
                        if duplicate:
                            raise ValueError("这个渠道已经配置过同名群聊")
                    args = (channel, identifier.strip(), name.strip(), int(enabled), subchannel.strip())
                    if group_id is None:
                        group_id = store.db.execute("INSERT INTO groups(channel,identifier,name,enabled,subchannel) VALUES (?,?,?,?,?)", args).lastrowid
                    elif store.db.execute("UPDATE groups SET channel=?,identifier=?,name=?,enabled=?,subchannel=? WHERE id=?", (*args, group_id)).rowcount != 1:
                        raise ValueError("群目标不存在，请刷新页面")
            except sqlite3.IntegrityError:
                message = "这个渠道已经配置过同名群聊" if channel == "xiaohongshu" else "这个渠道已经配置过同一群标识"
                raise ValueError(message) from None
            store.event("group", "已保存群目标配置")
            return next(group for group in store.groups() if group["id"] == group_id)

    def delete_group(self, group_id):
        if type(group_id) is not int:
            raise ValueError("群标识格式不正确")
        with WebStore(self.web_path) as store:
            with store.db:
                if store.db.execute("DELETE FROM groups WHERE id=?", (group_id,)).rowcount != 1:
                    raise ValueError("群目标不存在，请刷新页面")
            store.event("group", "已删除群目标配置")
        return {"deleted": True}

    def delivery_list(self):
        jobs = self.deliveries.list()
        xhs = self.xiaohongshu.state()
        jobs = [attach(job, 'delivery', message_key='last_error') for job in jobs]
        for job in jobs:
            if job['target_channel'] == 'xiaohongshu' and job['status'] == 'pending' and not xhs['ready']:
                job['waiting_reason'] = xhs['message'] if xhs['status'] != 'logged_in' else '小红书已登录，群发送配置尚未校准'
        with closing(self.update_notifications.connect()) as db:
            for job in jobs:
                row = db.execute('''SELECT b.work_key,b.title FROM update_batch_jobs m
                    JOIN update_batches b ON b.id=m.batch_id WHERE m.job_id=?''', (job['id'],)).fetchone()
                if not row:
                    continue
                job['snapshot_title'] = job['title']
                job['current_title'], error = self._display_title(row['work_key'], row['title'], db=db)
                if error:
                    job['title_error'] = error
        return jobs

    def delivery_page(self, *, page=1, page_size=50, status='', channel='', query_text='', job_id=None):
        page = int(page)
        page_size = int(page_size)
        result = self.deliveries.list_page(page=page, page_size=page_size, status=status,
                                           channel=channel, query_text=query_text, job_id=job_id)
        jobs = [attach(job, 'delivery', message_key='last_error') for job in result['items']]
        xhs = self.xiaohongshu.state()
        with closing(self.update_notifications.connect()) as db:
            for job in jobs:
                if job['target_channel'] == 'xiaohongshu' and job['status'] == 'pending' and not xhs['ready']:
                    job['waiting_reason'] = xhs['message'] if xhs['status'] != 'logged_in' else '小红书已登录，群发送配置尚未校准'
                row = db.execute('''SELECT b.work_key,b.title FROM update_batch_jobs m
                    JOIN update_batches b ON b.id=m.batch_id WHERE m.job_id=?''', (job['id'],)).fetchone()
                if row:
                    job['snapshot_title'] = job['title']
                    job['current_title'], error = self._display_title(row['work_key'], row['title'], db=db)
                    if error:
                        job['title_error'] = error
        result['items'] = jobs
        return result

    def delivery_enqueue(self, payload):
        if not isinstance(payload, dict):
            raise ValueError('发送请求格式不正确')
        message = payload.get('message')
        if not isinstance(message, dict):
            raise ValueError('消息内容格式不正确')
        # The desktop drivers currently provide text delivery only.  Reject
        # image jobs before they create a durable queue record, so an operator
        # never gets a task that can only fail after claiming it.
        if message.get('poster_path'):
            raise ValueError('当前发送端只支持文字消息，图片任务暂不支持')
        with WebStore(self.web_path) as store, store.db:
            store.db.execute('BEGIN IMMEDIATE')
            groups = store.groups()
            if 'group_ids' in payload:
                selected = payload['group_ids']
                if (not isinstance(selected, list) or not selected
                        or any(type(value) is not int or value < 1 for value in selected)):
                    raise ValueError('请选择有效的群目标')
                selected = set(selected)
                groups = [g for g in groups if g['id'] in selected and g['enabled']]
                if len(groups) != len(selected):
                    raise ValueError('目标群已停用或删除，请刷新后重新选择，本次未入队')
                if any(g['channel'] == 'qq_channel' for g in groups):
                    raise ValueError('QQ 频道/子频道尚未接入，不能加入发送队列')
            else:
                groups = [g for g in groups if g['enabled'] and g['channel'] in ('qq', 'xiaohongshu')]
            if 'expected_targets' in payload:
                store.check_targets(groups, payload['expected_targets'])
            jobs = self.deliveries.enqueue(groups, message, payload.get('operation_id', ''), db=store.db)
            store.db.execute('INSERT INTO activity(action,detail) VALUES (?,?)',
                             ('delivery', f'已为 {len(jobs)} 个群目标准备发送任务'))
        return [attach(job, 'delivery', message_key='last_error') for job in jobs]

    def delivery_claim(self, payload):
        result = self.agent_health.perform('', lambda db: self.deliveries.claim(
            payload.get('id') if isinstance(payload, dict) else None, db=db, can_claim=self.allow_delivery_job))
        return attach(result, 'delivery', message_key='last_error') if result else None

    def allow_delivery_job(self, db, job):
        """Apply channel readiness and update-subscription freshness checks."""
        return self.xiaohongshu.allow_job(db, job) and self.update_notifications.allow_job(db, job)

    def delivery_finish(self, payload, owner=None):
        payload = payload if isinstance(payload, dict) else {}
        if owner is not None:
            result = self.agent_health.perform(owner, lambda db: self.deliveries.finish(
                payload.get('id'), payload.get('status'), payload.get('error', ''), db=db))
            return attach(result, 'delivery', message_key='last_error')
        result = self.agent_health.perform('', lambda db: self.deliveries.finish(
            payload.get('id'), payload.get('status'), payload.get('error', ''), db=db))
        return attach(result, 'delivery', message_key='last_error')

    @staticmethod
    def _check_delivery_attempt(db, payload):
        if 'expected_attempts' not in payload:
            return
        attempts = payload['expected_attempts']
        if type(attempts) is not int or not 0 <= attempts <= 2**63 - 1 or not db.execute(
                'SELECT 1 FROM delivery_jobs WHERE id=? AND attempts=?',
                (payload['id'], attempts)).fetchone():
            raise ValueError('发送次数已变化，请刷新队列并重新核对最近一次结果')

    def delivery_retry(self, payload):
        if not isinstance(payload, dict) or set(payload) - {'expected_attempts'} != {'id'} or type(payload.get('id')) is not int:
            raise ValueError('重试任务标识格式不正确')
        with WebStore(self.web_path) as store, store.db:
            store.db.execute('BEGIN IMMEDIATE')
            self._check_delivery_attempt(store.db, payload)
            result = self.deliveries.retry_failed(payload['id'], db=store.db, can_retry=self.update_notifications.allow_job)
            if result.get('status') == 'pending':
                message = f"已将发送失败任务 {payload['id']} 重新加入队列"
            elif result.get('status') == 'cancelled':
                message = f"发送失败任务 {payload['id']} 已取消，群目标或作品通知配置已变化"
            else:
                message = f"发送失败任务 {payload['id']} 未重新入队，当前状态为 {result.get('status', '未知')}"
            store.db.execute('INSERT INTO activity(action,detail) VALUES (?,?)', ('delivery', message))
        return attach(result, 'delivery', message_key='last_error')

    def delivery_reconcile(self, payload):
        if (not isinstance(payload, dict) or set(payload) - {'expected_attempts'} != {'id', 'status'}
                or type(payload.get('id')) is not int or payload.get('status') not in ('sent', 'failed')):
            raise ValueError('核对结果格式不正确')
        with WebStore(self.web_path) as store, store.db:
            store.db.execute('BEGIN IMMEDIATE')
            self._check_delivery_attempt(store.db, payload)
            result = self.deliveries.reconcile_unknown(payload['id'], payload['status'], db=store.db)
            detail = '已人工核对发送成功' if payload['status'] == 'sent' else '已人工核对确认未发送'
            store.db.execute('INSERT INTO activity(action,detail) VALUES (?,?)',
                             ('delivery', f"任务 {payload['id']} {detail}"))
        return attach(result, 'delivery', message_key='last_error')

    def delivery_recover(self, owner=''):
        jobs = self.agent_health.perform(owner, lambda db: self.deliveries.recover_orphans(db=db))
        if jobs:
            with WebStore(self.web_path) as store:
                store.event("delivery", f"已将 {len(jobs)} 条中断的发送任务移为待核对，不会自动重发")
        return {"recovered": [job["id"] for job in jobs]}

    def pair_sender_agent(self, persist=None):
        token = secrets.token_urlsafe(36)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with WebStore(self.web_path) as store:
            with store.db:
                store.db.execute('BEGIN IMMEDIATE')
                if persist is not None:
                    persist(token)
                store.db.execute("INSERT INTO settings VALUES ('sender_token_hash',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(token_hash),))
                store.db.execute("DELETE FROM sender_lease")
                store.db.execute("INSERT INTO activity(action,detail) VALUES ('sender',?)", ('已重新配对 Windows 执行端',))
        if persist is None:
            self._sync_local_sender_token(token)
        return {"token": token}

    def _sync_local_sender_token(self, token):
        """Refresh the token in an existing local sender config after pairing."""
        config_path = self.project_sender.config_path
        if not config_path.is_file():
            return False
        try:
            from .sender_agent import _atomic_json, load_config
            config = load_config(config_path)
            self.project_sender.validate_address(config["base_url"])
            config["token"] = token
            _atomic_json(config_path, config)
        except (OSError, ValueError):
            return False
        return True

    def start_sender_agent(self):
        return self.project_sender.start()

    def sender_agent_authorized(self, token):
        if not isinstance(token, str) or not token:
            return False
        with WebStore(self.web_path) as store:
            expected = store.settings().get("sender_token_hash", "")
        actual = hashlib.sha256(token.encode("utf-8")).hexdigest()
        return bool(expected) and hmac.compare_digest(expected, actual)

    def preview(self, payload):
        values = {key: payload.get(key, "") for key in VARIABLES}
        if any(not isinstance(v, str) or len(v) > 10000 for v in values.values()) or not values["title"].strip():
            raise ValueError("请填写作品名称，预览内容不能超过 10000 字")
        results = []
        for drive in Drive:
            link = values[f"{drive.value}_url"].strip()
            values[f"{drive.value}_url"] = link
            if link:
                result = DriveResult(drive, "available", "preview-only", link)
                if not can_deliver_group_message((result,)):
                    raise ValueError("分享链接必须是对应百度或夸克网盘的 HTTPS 分享地址")
                results.append(result)
        if not results:
            raise ValueError("预览至少需要一个百度或夸克分享链接")
        with WebStore(self.web_path) as store:
            template = payload.get("template", store.settings().get("message_template", DEFAULTS["message_template"]))
        validate_template(template)
        return {"text": template.format(**values), "sent": False, "links_verified_online": False}

    def probe(self):
        base, token = self.credentials()
        try:
            client = CasClient(base, token)
            data = client.read_data()
            service = service_identity(base, token)
            remote = self.remote.discover(service, data)
            self.repair_integrations(service)
        except (CasError, ValueError):
            with WebStore(self.web_path) as store:
                store.update({"last_probe": None})
                store.event("probe", "连接测试失败，请检查地址、令牌和服务状态")
            raise
        summary = {"accounts": [{"name": row['account'], "drive_type": row['drive'], "enabled": row['enabled']} for row in remote['accounts']], "task_count": len(data["tasklist"])}
        with WebStore(self.web_path) as store:
            store.update({"last_probe": summary})
            store.event("probe", "转存服务只读连接测试通过")
        return summary

    def connect(self, payload):
        self.save_settings(payload)
        return self.probe()

    def refresh_engine(self):
        if not self.engine:
            raise ValueError('当前未启用内置转存引擎')
        result = self.probe()
        if any(a['enabled'] and a['linked'] for a in self.remote.state(self.service_id())['accounts']):
            self.remote.sync(self.service_id())
        return result

    def remote_action(self, action, payload):
        drive, account = payload.get('drive'), payload.get('account')
        if drive is not None and (drive not in ('baidu', 'quark') or not isinstance(account, str) or not account):
            raise ValueError('网盘或账号格式不正确')
        if drive is None and account is not None:
            raise ValueError('需要同时提供网盘和账号')
        credentials = self.credentials()
        service = service_identity(*credentials)
        if action == 'link':
            return self.remote.link(service, drive, account, payload.get('linked'))
        if action == 'cancel':
            return self.remote.cancel(service, drive, account)
        if action == 'sync':
            # Refresh availability before requesting another scan; never let CAS select a default account.
            self.probe()
            return self.remote.sync(service, drive, account)
        if action == 'retry-failed':
            # Revalidate the configured service before requeueing only failed directories.
            self.probe()
            return self.remote.retry_failed(service, drive, account)
        if action == 'directory':
            if not any(a['drive'] == drive and a['account'] == account and a['enabled'] and a['linked'] for a in self.remote.state(service)['accounts']):
                raise ValueError('请选择可用的已关联账号')
            client = CasClient(*credentials)
            self.remote.validate_account(client, drive, account)
            result = client.read_directory(account, drive, payload.get('fid', '0'))
            if service != self.service_id():
                raise ValueError('连接配置已改变，请重新浏览目录')
            return result
        raise ValueError('操作不存在')

    def inventory(self, search="", page=1):
        if type(page) is not int or page < 1 or page > 100000:
            raise ValueError("页码不正确")
        with Store(self.core_path) as store:
            folders = self._all_folders(store)
            rows = sorted((f for f in folders if search.casefold() in f.name.casefold() or search.casefold() in f.path.casefold()), key=lambda f: (f.drive, f.account, f.path))
            return {"folders": [asdict(f) for f in rows[(page-1)*50:page*50]], "page": page, "total": len(rows), "page_size": 50}

    def inventory_tree(self, search='', drive=None, account=None, parent='/'):
        if (not isinstance(search, str) or len(search) > 500
                or not isinstance(parent, str) or not parent.startswith('/')
                or any(part in ('.', '..') for part in parent.split('/'))
                or (parent != '/' and (parent.endswith('/') or '//' in parent))):
            raise ValueError('目录路径或搜索条件格式不正确')
        if (drive is None) != (account is None) or (drive is not None and (
                drive not in ('baidu', 'quark') or not isinstance(account, str) or not account)):
            raise ValueError('需要同时指定网盘和账号')
        if drive is None and parent != '/':
            raise ValueError('读取子目录需要指定网盘和账号')
        service = self.service_id()
        accounts = self.remote.state(service)['accounts']
        linked = {(a['drive'], a['account']) for a in accounts if a['enabled'] and a['linked']}
        scan_roots = {}
        for row in accounts:
            key = (row.get('drive'), row.get('account'))
            root = row.get('sync_root_path') or '/'
            if key[0] in ('baidu', 'quark') and isinstance(key[1], str) and isinstance(root, str) and root.startswith('/'):
                scan_roots[key] = root

        def in_scan_root(folder, root):
            return root == '/' or folder.path == root or folder.path.startswith(root.rstrip('/') + '/')

        with Store(self.core_path) as store:
            folders = self._all_folders(store, service)
        metadata = self.catalog_titles.metadata_many(service, folders)
        if drive is not None:
            root = scan_roots.get((drive, account), '/')
            rows = [f for f in folders if f.drive == drive and f.account == account and in_scan_root(f, root)]
            effective_parent = root if parent == '/' and root != '/' else parent
            return {'folders': directory_children(rows, effective_parent, search, metadata), 'parent': effective_parent}
        groups = {}
        for folder in folders:
            groups.setdefault((folder.drive.value, folder.account), []).append(folder)
        for key in linked:
            groups.setdefault(key, [])
        result = []
        work_times = {}
        for (kind, name), rows in sorted(groups.items()):
            root = scan_roots.get((kind, name), '/')
            rows = [folder for folder in rows if in_scan_root(folder, root)]
            children = directory_children(rows, root, search, metadata, work_times=work_times)
            if search and not children:
                continue
            result.append({'drive': kind, 'account': name, 'folders': children,
                           'total': len(rows), 'share_enabled': (kind, name) in linked})
        for group in result:
            for folder in group['folders']:
                folder['work_latest_file_ms'] = work_times.get(folder['display_title'])
        return {'groups': result, 'total': len(folders)}

    def _catalog_folder(self, payload, service):
        """Resolve only an exact currently indexed real directory, never a fuzzy title."""
        drive, account, fid, path = (payload.get(key) for key in ('drive', 'account', 'folder_id', 'path'))
        if (drive not in ('baidu', 'quark')
                or any(not isinstance(value, str) or not value or len(value) > limit
                       or any(ord(char) < 32 or ord(char) == 127 for char in value)
                       for value, limit in ((account, 200), (fid, 4096), (path, 8192)))
                or not path.startswith('/') or path == '/' or path.endswith('/') or '//' in path
                or '\\' in path or any(part in ('.', '..') for part in path.split('/'))):
            raise ValueError('请选择仓库中真实文件夹，目录身份或路径不正确')
        if service != self.service_id():
            raise ValueError('网盘连接配置已变化，请刷新目录后重试')
        with Store(self.core_path) as store:
            matches = [folder for folder in self._all_folders(store, service)
                       if (str(folder.drive), folder.account, folder.folder_id, folder.path) == (drive, account, fid, path)]
        if len(matches) != 1:
            raise ValueError('文件夹与当前仓库索引不一致，请刷新目录后重试')
        return matches[0]

    def catalog_title(self, payload):
        if not isinstance(payload, dict) or set(payload) != {
                'drive', 'account', 'folder_id', 'path', 'formal_title', 'title_revision'}:
            raise ValueError('正式片名修改参数不正确')
        with self.remote.lock:
            service = self.service_id()
            folder = self._catalog_folder(payload, service)
            result = self.catalog_titles.save(service, folder, payload['formal_title'], payload['title_revision'])
            synced = [{'drive': str(folder.drive), 'account': folder.account,
                       'folder_id': folder.folder_id, 'path': folder.path, **result}]
            with Store(self.core_path) as core:
                work_keys = {row[0] for row in core.db.execute(
                    'SELECT work_key FROM work_folders WHERE drive=? AND account=? AND folder_id=?',
                    (str(folder.drive), folder.account, folder.folder_id))}
            with WebStore(self.web_path) as store:
                work_keys.update(row[0] for row in store.db.execute(
                    'SELECT work_key FROM remote_links WHERE service=? AND drive=? AND account=? AND fid=?',
                    (service, str(folder.drive), folder.account, folder.folder_id)))
            # A directory explicitly associated with multiple works is ambiguous;
            # keep the user edit local rather than renaming another work.
            if len(work_keys) == 1:
                for update in self._sync_catalog_title_for_work(service, next(iter(work_keys)), result['formal_title']):
                    identity = (update['drive'], update['account'], update['folder_id'], update['path'])
                    if not any((row['drive'], row['account'], row['folder_id'], row['path']) == identity for row in synced):
                        synced.append(update)
            return {**result, 'synced_folders': synced}

    def catalog_share_preview(self, payload):
        if (not isinstance(payload, dict) or not {'drive', 'account', 'folder_id', 'path'} <= set(payload)
                or set(payload) - {'drive', 'account', 'folder_id', 'path', 'refresh'}
                or type(payload.get('refresh', False)) is not bool):
            raise ValueError('分享文案请求参数不正确')
        service = self.service_id()
        with self.remote.lock:
            folder = self._catalog_folder(payload, service)
            title = self.catalog_titles.metadata(service, folder)['formal_title']
            candidates = self._preview_folders(service, title)
            if not any(self.catalog_titles.identity(candidate) == self.catalog_titles.identity(folder)
                       for candidate in candidates):
                raise ValueError('请先关联并同步这个网盘账号，再生成分享文案')
        links, warnings = [], []
        for candidate in candidates:
            try:
                result = self.catalog_share({'drive': str(candidate.drive), 'account': candidate.account,
                    'folder_id': candidate.folder_id, 'path': candidate.path,
                    'refresh': payload.get('refresh', False)}, existing_only=True)
                if result.get('state') == 'not_shared':
                    continue
                links.append({'drive': str(candidate.drive), 'account': candidate.account,
                    'folder_id': candidate.folder_id, 'path': candidate.path,
                    'formal_title': title, 'url': result['url'], 'cached': result.get('cached') is True})
            except ValueError as error:
                label = '百度网盘' if candidate.drive == Drive.BAIDU else '夸克网盘'
                warnings.append(f'{label}（{candidate.account}）：{error}')
        with self.remote.lock:
            # Network reads can take time. Recheck the selected title and exact
            # directory identities before combining any links into one message.
            current = self._catalog_folder(payload, service)
            if self.catalog_titles.metadata(service, current)['formal_title'] != title:
                raise ValueError('正式片名已发生变化，请重新生成分享文案')
            valid = {self.catalog_titles.identity(row) for row in self._preview_folders(service, title)}
            included, seen = [], set()
            for row in links:
                identity = tuple(row[key] for key in ('drive', 'account', 'folder_id', 'path'))
                key = row['drive'], row['url']
                if identity in valid and key not in seen:
                    included.append(row); seen.add(key)
        if not included:
            reason = '；'.join(dict.fromkeys(warnings))
            raise ValueError('同一正式片名下暂无可展示的已有永久分享链接。' +
                             (reason[:1000] if reason else '可先在对应目录获取分享链接，再生成文案。'))
        with WebStore(self.web_path) as store:
            template = store.settings().get('message_template', DEFAULTS['message_template'])
        validate_template(template)
        return {'text': render_existing_shares(template, title, included), 'formal_title': title,
                'sent': False, 'links_verified': True,
                'links_verified_online': all(not row['cached'] for row in included), 'links': included,
                'warnings': list(dict.fromkeys(warnings))}

    def _preview_folders(self, service, title):
        accounts = self.remote.state(service)['accounts']
        linked = {(row['drive'], row['account']) for row in accounts if row['enabled'] and row['linked']}
        folders = self.remote.folders(service)
        metadata = self.catalog_titles.metadata_many(service, folders)
        # Equality is intentional: seasons, punctuation and other title changes
        # must be an explicit administrator choice, never a fuzzy pairing.
        return sorted((folder for folder in folders
                       if (str(folder.drive), folder.account) in linked and folder.folder_id
                       and metadata[self.catalog_titles.identity(folder)]['formal_title'] == title),
                      key=lambda folder: self.catalog_titles.identity(folder))

    def catalog_statistics(self, payload):
        if (not isinstance(payload, dict) or set(payload) != {'drive', 'account'}
                or payload['drive'] not in ('baidu', 'quark')
                or not isinstance(payload['account'], str) or not payload['account']):
            raise ValueError('请选择已关联的网盘账号读取统计')
        drive, account = payload['drive'], payload['account']
        credentials = self.credentials()
        service = service_identity(*credentials)
        if not service or not any(a['drive'] == drive and a['account'] == account
                and a['enabled'] and a['linked'] for a in self.remote.state(service)['accounts']):
            raise ValueError('请先关联并同步这个网盘账号，再读取分享统计')
        folders = [{'folder_id': f.folder_id, 'path': f.path} for f in self.remote.folders(service)
                   if f.drive == drive and f.account == account]
        if len(folders) > 1000:
            raise ValueError('单个账号的统计目前最多支持 1000 个目录，请缩小统计范围后重试')
        if len({f['folder_id'] for f in folders}) != len(folders):
            raise ValueError('目录索引标识异常，请重新同步后读取统计')
        base = {'drive': drive, 'account': account, 'scope': 'all_recognized_shares'}
        if not folders:
            return {**base, 'state': 'available', 'complete': True, 'folder_stats': {},
                    'record_count': 0, 'updated_at': '', 'reason': '暂无已同步的真实目录'}
        client = CasClient(*credentials)
        self.remote.validate_account(client, drive, account)
        try:
            data = client.read_share_statistics(account, folders)
        except CasError:
            if service != self.service_id():
                raise ValueError('网盘连接配置已变化，请重新读取统计')
            return {**base, 'state': 'unavailable', 'complete': False, 'folder_stats': {},
                    'record_count': 0, 'updated_at': '', 'reason': '网盘统计暂时无法读取，请检查账号登录状态或更新服务后重试'}
        if service != self.service_id():
            raise ValueError('网盘连接配置已变化，请重新读取统计')
        if (data.get('account_name') != account or data.get('drive_type') != drive
                or data.get('state') not in ('available', 'partial', 'unavailable', 'unsupported')
                or type(data.get('complete')) is not bool
                or not isinstance(data.get('folder_stats'), dict)):
            raise ValueError('网盘统计的账号、网盘或数据结构未通过核对')
        clean = {}
        ids = {f['folder_id'] for f in folders}
        for fid, row in data['folder_stats'].items():
            if fid not in ids:
                continue
            if (not isinstance(row, dict) or row.get('state') not in ('available', 'no_shares', 'unavailable')
                    or type(row.get('share_count')) is not int or not 0 <= row['share_count'] <= 10000
                    or any(v is not None and (type(v) is not int or not 0 <= v <= 9007199254740991)
                           for v in (row.get('views'), row.get('downloads'), row.get('saves')))):
                raise ValueError('网盘统计次数格式异常，未显示为有效数据')
            clean[fid] = {key: row.get(key) for key in ('views', 'downloads', 'saves', 'share_count', 'state')}
        record_count = data.get('record_count')
        if type(record_count) is not int or not 0 <= record_count <= 10000:
            raise ValueError('网盘统计的分享记录数量异常')
        reasons = {
            'history_incomplete': '分享记录未完整读取，当前仅显示已识别记录的小计',
            'history_unavailable': '网盘分享统计暂时无法读取，请检查账号登录状态后重试',
            'folder_lookup_unavailable': '部分目录身份未能确认，未将无法对应的记录计入统计',
            'unmapped_shares': '仅合计可精确对应单个目录的分享记录，多目录或无法归属的记录未计入',
            'unsupported': '该网盘暂时无法把统计可靠对应到目录，暂不提供',
            'account_changed': '账号登录状态在读取期间发生变化，请重新读取',
            'deadline_exceeded': '统计读取超时，当前仅显示已识别记录的小计',
            'statistics_history_incomplete': '分享记录未完整读取，当前仅显示已识别记录的小计',
            'statistics_unavailable': '网盘分享统计暂时无法读取，请检查账号登录状态后重试',
            'statistics_folder_unavailable': '部分目录身份未能确认，请刷新仓库后重试',
            'statistics_scope_partial': '部分分享或计数无法可靠归属，当前显示已识别记录的小计；-- 表示暂无可确认数据',
            'statistics_root_unavailable': '夸克暂时无法把分享计数可靠对应到单个目录，暂不提供',
            'statistics_account_changed': '账号登录状态在读取期间发生变化，请重新读取',
            'statistics_busy': '网盘统计正在读取，请稍后重试',
            'statistics_timeout': '统计读取超时，当前仅显示已识别记录的小计',
        }
        reason = reasons.get(data.get('reason_code'), '')
        if data['state'] in ('unavailable', 'unsupported'):
            clean = {}
            reason = reason or '网盘暂未提供可核实的分享统计，请稍后重试'
        elif not data['complete']:
            reason = reason or reasons['history_incomplete']
        updated_at = data.get('updated_at', '')
        if not isinstance(updated_at, str) or len(updated_at) > 64:
            raise ValueError('网盘统计时间格式异常')
        return {**base, 'state': data['state'], 'complete': data['complete'], 'folder_stats': clean,
                'record_count': record_count, 'updated_at': updated_at, 'reason': reason}

    def catalog_share_refresh(self, payload):
        if not isinstance(payload, dict) or payload:
            raise ValueError('刷新分享链接的请求参数不正确')
        self.catalog_shares.clear()
        return {'refreshed': True}

    def catalog_share(self, payload, *, existing_only=False):
        fields = {'drive', 'account', 'folder_id', 'path'}
        if (not isinstance(payload, dict) or not fields <= set(payload)
                or set(payload) - fields - {'refresh'} or type(payload.get('refresh', True)) is not bool):
            raise ValueError('分享请求参数不正确')
        drive, account = payload['drive'], payload['account']
        fid, path = payload['folder_id'], payload['path']
        if drive not in ('baidu', 'quark') or not all(isinstance(v, str) and v for v in (account, fid, path)):
            raise ValueError('请选择已关联账号中的真实文件夹')
        credentials = self.credentials()
        service = service_identity(*credentials)

        def validate_target():
            with self.remote.lock:
                if service != self.service_id():
                    raise ValueError('连接配置已改变，请重新获取分享链接')
                if not service or not any(a['drive'] == drive and a['account'] == account and a['enabled'] and a['linked']
                                          for a in self.remote.state(service)['accounts']):
                    raise ValueError('请先关联并同步这个网盘账号，再获取永久分享链接')
                if not any(f.drive == drive and f.account == account and f.folder_id == fid and f.path == path
                           for f in self.remote.folders(service)):
                    raise ValueError('文件夹与当前仓库索引不一致，请重新同步后再试')

        validate_target()
        with self.catalog_shares.guard((service, drive, account, fid, path)):
            generation = self.catalog_shares.generation()
            client = CasClient(*credentials)
            fingerprint = self.remote.validate_account(client, drive, account)
            validate_target()
            key = self.catalog_shares.key(service, drive, account, fingerprint, fid, path)
            if payload.get('refresh', True) is False:
                cached = self.catalog_shares.get(key, drive, generation=generation)
                if cached:
                    validate_target()
                    if generation != self.catalog_shares.generation():
                        raise ValueError('目录已刷新，请重新获取分享链接')
                    return cached
            # An explicit refresh cannot leave an old preview usable on failure.
            self.catalog_shares.discard(key, generation=generation)
            options = {'folder_id': fid, **({'existing_only': True} if existing_only else {})}
            result = self.own_shares.permanent(service, account, drive, path, **options)
            validate_target()
            if generation != self.catalog_shares.generation():
                raise ValueError('目录已刷新，请重新获取分享链接')
            if existing_only and isinstance(result, dict) and result.get('state') == 'not_shared':
                return result
            if not isinstance(result, dict) or result.get('state') != 'verified' or result.get('permanent') is not True:
                raise ValueError(result.get('reason') if isinstance(result, dict) and result.get('reason')
                                 else '尚未确认永久分享链接，请稍后重试')
            if self.catalog_shares.put(key, drive, result, generation=generation) is False:
                raise ValueError('目录已刷新，请重新获取分享链接')
            return result

    def _all_folders(self, store, service=None):
        # A synchronized live entry takes precedence over a stale manual import with the same identity.
        identity = lambda f: (f.drive, f.account, f.folder_id)
        return list({identity(f): f for f in (*store.all_folders(), *self.remote.folders(self.service_id() if service is None else service))}.values())

    def import_inventory(self, data):
        folders = parse_inventory(data)
        with Store(self.core_path) as store:
            with store.db:
                store.db.executemany("INSERT INTO folders VALUES (?,?,?,?,?) ON CONFLICT(drive,account,folder_id) DO UPDATE SET name=excluded.name,path=excluded.path", ((f.drive.value, f.account, f.folder_id, f.name, f.path) for f in folders))
        with WebStore(self.web_path) as store:
            store.event("inventory", f"已导入 {len(folders)} 条文件夹清单")
        return {"received": len(folders)}

    def match(self, payload, confirm=False):
        service = self.service_id()
        work = work_from_fields(payload.get("title"), payload.get("year"), payload.get("season"))
        with Store(self.core_path) as store:
            existing_key = self._catalog_work_key(work.title, work.year, work.season)
            if existing_key:
                work = type(work)(existing_key, work.title, work.year, work.season)
            store.upsert_work(work)
            if confirm:
                drive, account, fid = Drive(payload.get('drive')), payload.get('account'), payload.get('folder_id')
                folder = next((f for f in self.remote.folders(service) if (f.drive, f.account, f.folder_id) == (drive, account, fid)), None)
                if folder:
                    self.remote.confirm(service, work.key, folder)
                else:
                    store.confirm_link(work.key, drive, account, fid)
            all_folders = self._all_folders(store, service)
            confirmed = (*store.folders_for(work.key), *self.remote.folders(service, work.key))
            match = resolve(work, all_folders, confirmed)
            # Keep unconfirmed candidates visible after the first drive is linked.
            candidates = resolve(work, all_folders, ()).folders
            identity = lambda f: (f.drive, f.account, f.folder_id)
            confirmed_ids = {identity(f) for f in confirmed}
            visible = {identity(f): f for f in (*confirmed, *candidates)}
        if confirm:
            with WebStore(self.web_path) as store:
                store.event("match", "已确认作品与原文件夹对应关系")
        return {"work": asdict(work), "status": match.status,
                "folders": [{**asdict(f), "confirmed": identity(f) in confirmed_ids} for f in visible.values()]}
