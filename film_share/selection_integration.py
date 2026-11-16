"""Read-only adapters between automatic selection and existing Binding data."""
import hashlib
import json

from .discovery_hub import source_fingerprint
from .matching import normalize_title


def library_snapshot(app):
    with app.remote.lock:
        service = app.service_id()
        accounts = [row for row in app.remote.state(service)['accounts']
                    if row.get('enabled') and row.get('linked')]
        if not service or not accounts:
            return dict(ready=False, reason='请先关联网盘账号并完成整个仓库同步',
                        titles=[], registered_titles=[], revision='')
        if any(row.get('status') != 'complete' or not row.get('accessible')
               or row.get('health') == 'auth_required' for row in accounts):
            return dict(ready=False, reason='仓库尚未完整同步或账号需要重新登录，暂不判断缺片',
                        titles=[], registered_titles=[], revision='')
        # Only the current, fingerprint-bound live index proves cloud content.
        # Historical manual imports may belong to removed accounts or folders.
        folders = app.remote.folders(service)
        metadata = app.catalog_titles.metadata_many(service, folders)
        titles, identities = set(), []
        for folder in folders:
            key = app.catalog_titles.identity(folder)
            formal = metadata[key]['formal_title']
            titles.update((folder.name, formal))
            identities.append((*key, folder.name, formal))
        registrations = app.resources.all()
        registered = set()
        for row in registrations:
            formal, _ = app._display_title(row['work_key'], row['title'])
            registered.update((row['title'], formal))
        sources = app._discovery_sources()
        if not any(row.get('enabled') for row in sources):
            return dict(ready=False, reason='请先在基础配置中启用至少一个资源来源',
                        titles=[], registered_titles=[], revision='')
        if service != app.service_id():
            return dict(ready=False, reason='连接配置已变化，请等待仓库重新同步',
                        titles=[], registered_titles=[], revision='')
        revision = hashlib.sha256(json.dumps({
            'service': service, 'accounts': accounts,
            'folders': sorted(identities), 'registered': sorted(registered),
            'sources': sorted(source_fingerprint(row) for row in sources),
        }, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        return dict(ready=True, reason='', titles=sorted(titles),
                    registered_titles=sorted(registered), revision=revision)


def search_current_sources(app, title):
    sources = [source['id'] for source in app._discovery_sources() if source.get('enabled')]
    if not sources:
        raise ValueError('请先在基础配置中启用至少一个资源来源')
    return app.discover_resource('search', {'source_ids':sources, 'keyword':title})


def prefill_selection(app, payload):
    if (not isinstance(payload, dict) or set(payload) != {'id','candidate_id'}
            or any(type(payload[key]) is not int or payload[key] < 1 for key in payload)):
        raise ValueError('请选择一条选片记录及其资源候选')
    item = app.auto_selection.get_item(payload['id'])
    if item.get('status') == 'ignored':
        raise ValueError('该作品已忽略，请先恢复后再核对')
    candidate = next((row for row in item.get('candidates', [])
                      if row.get('id') == payload['candidate_id']), None)
    if candidate is None:
        raise ValueError('该资源候选不属于当前选片结果，请刷新后重试')
    detail = app.discovery.prefill(payload['candidate_id'], app._discovery_sources(),
                                   source_id=candidate['source_id'], source_url=candidate['source_url'])
    if normalize_title(detail.get('title', '')) != normalize_title(item['title']):
        raise ValueError('资源候选片名已变化，请重新选片并核对')
    # Use the selected canonical display title, while keeping source evidence
    # and all registration/transfer decisions in the existing workflow.
    detail['title'] = item['title']
    if not detail.get('poster_url'):
        detail['poster_url'] = item.get('poster_url', '')
    return detail
