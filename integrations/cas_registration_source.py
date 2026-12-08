"""Read the exact registered Baidu or Quark share without transferring any files."""
import re
from time import monotonic
from urllib.parse import parse_qs

from .cas_followup_bridge import (
    _Listing, _RemoteError, _account, _baidu_share_root, _entry, _failure,
    _ok, _path, _quark_directories, _quark_share_token, _share_parts,
)


MAX_PAGES = 32
MAX_ENTRIES = 3000
MAX_LEVELS = 10
SCAN_SECONDS = 22


def _snapshot(state, *, complete=False, files=None, labels=(), title='', description=''):
    return {'state': state, 'complete': complete, 'files': files or [],
            'labels': list(dict.fromkeys(filter(None, (title, description, *labels)))),
            'title': title, 'description': description}


def _metadata_text(metadata, *keys):
    for key in keys:
        value = metadata.get(key)
        if isinstance(value, str) and 0 < len(value.strip()) <= 1000:
            return ' '.join(value.split())
    return ''


def _transfer_entry(raw, baidu):
    entry, folder = _entry(raw, baidu)
    if not baidu and 'dir' not in raw and raw.get('file_type') not in (0, 1):
        raise ValueError('Source entry type unavailable')
    if not folder:
        fid = raw.get('fs_id') if baidu else raw.get('fid')
        token = fid if baidu else raw.get('share_fid_token')
        if (isinstance(fid, (str, int)) and not isinstance(fid, bool) and str(fid)
                and str(fid) != '0' and (not baidu or str(fid).isascii() and str(fid).isdigit())
                and isinstance(token, (str, int)) and not isinstance(token, bool) and str(token)):
            entry.update(save_fid=str(fid), save_token=str(token),
                         source_mtime=raw.get('server_mtime' if baidu else 'updated_at'))
    return entry, folder


def _listing(adapter, drive, share, deadline, transfer=False):
    return _Listing(adapter, drive, share, max_requests=MAX_PAGES,
                    max_items=MAX_ENTRIES, max_depth=MAX_LEVELS, deadline=deadline,
                    parse_entry=_transfer_entry if transfer else _entry)


def _read_entries(listing, fid, entries, *, metadata=None, selected_name=''):
    # Keep relative directory names so the caller can separate seasons,
    # extras and other works. Never include the share owner's absolute path.
    files = listing.walk(fid, selected_name, initial=entries)
    if not listing.complete:
        return _snapshot('unavailable')
    public = [{key: row[key] for key in ('name', 'path', 'size', 'save_fid', 'save_token', 'source_mtime') if key in row}
              for row in files]
    labels = [selected_name] if selected_name else []
    if len(entries) == 1 and entries[0][1]:
        labels.append(entries[0][0]['name'])
    metadata = metadata or {}
    result = _snapshot('available' if public else 'empty', complete=True, files=public, labels=labels,
                       title=_metadata_text(metadata, 'title', 'share_title', 'share_name'),
                       description=_metadata_text(metadata, 'description', 'share_desc', 'share_description'))
    if listing.parse_entry is _transfer_entry:
        result['wrapper'] = selected_name or (entries[0][0]['name'] if len(entries) == 1 and entries[0][1] else '')
    return result


def _single_file(entry, metadata=None):
    metadata = metadata or {}
    row = {'name': entry['name'], 'path': entry['name'], 'size': entry['size']}
    row.update({key: entry[key] for key in ('save_fid', 'save_token', 'source_mtime') if key in entry})
    return _snapshot('available', complete=True, files=[row],
                     title=_metadata_text(metadata, 'title', 'share_title', 'share_name'),
                     description=_metadata_text(metadata, 'description', 'share_desc', 'share_description'))


def _quark(adapter, share_id, code, fragment, deadline, *, transfer=None):
    directories = _quark_directories(fragment)
    token, issue = _quark_share_token(adapter, share_id, code)
    if issue:
        return _snapshot(issue)
    if transfer is not None:
        transfer['stoken'] = token
    listing = _listing(adapter, 'quark', {'pwd_id': share_id, 'stoken': token}, deadline, transfer is not None)
    fid = directories[-1]
    selected_name = ''
    if len(directories) > 1:
        # The link label is editable. Read the provider's entry and exact ID
        # before using a selected item's name or classifying it as a file.
        parent = listing.directory(directories[-2])
        selected = next(((entry, folder) for entry, folder in parent if entry['fid'] == fid), None)
        if transfer is not None and (not selected or not listing.complete):
            return _snapshot('unavailable')
        if selected:
            entry, folder = selected
            if not folder:
                return _single_file(entry)
            selected_name = entry['name']
    entries = listing.directory(fid)
    if not entries and fid != '0' and not selected_name:
        return _snapshot('unavailable')
    return _read_entries(listing, fid, entries, selected_name=selected_name,
                         metadata=listing.share_metadata if fid == '0' else None)


def _baidu_root_complete(meta, rows):
    wrapper = meta['file_list']
    if isinstance(wrapper, dict):
        if any(wrapper.get(k) not in (None, False, 0, '0') for k in ('has_more', 'is_truncated')):
            return False
        if 'total' in wrapper:
            return type(wrapper['total']) is int and wrapper['total'] == len(rows)
    # An embedded full page with no total cannot prove that all root
    # selections were included. Listing their parent could include siblings
    # that the owner never selected for this share.
    return len(rows) < 100


def _baidu(adapter, share_id, code, fragment, deadline, *, transfer=None):
    meta, rows, issue = _baidu_share_root(adapter, share_id, code)
    if issue:
        return _snapshot(issue)
    share = {'uk': meta.get('share_uk') or meta['uk'], 'shareid': meta['shareid']}
    listing = _listing(adapter, 'baidu', share, deadline, transfer is not None)
    if transfer is not None:
        transfer['stoken'] = share_id + ':' + code
    if len(rows) > MAX_ENTRIES:
        return _snapshot('unavailable')
    entries = [listing.parse_entry(raw, True) for raw in rows]
    if len({e['fid'] for e, _ in entries}) != len(entries):
        return _snapshot('unavailable')
    listing.entries = len(entries)
    route = fragment.strip('/')
    path = '/'
    if route.startswith('list/path='):
        paths = parse_qs(route[5:]).get('path', [])
        if len(paths) != 1:
            return _snapshot('unavailable')
        path = _path(paths[0])
    elif match := re.fullmatch(r'list/share/(\d+)', route):
        path = next((entry['fid'] for (entry, _), raw in zip(entries, rows)
                     if str(raw.get('fs_id')) == match[1]), '')
        if not path:
            path, _ = adapter._bfs_share_tree(rows, share['uk'], share['shareid'], meta.get('bdstoken', ''),
                                              match[1], max_requests=5)
            if not path:
                return _snapshot('unavailable')
            path = _path(path)
    elif route not in ('', 'list/share'):
        return _snapshot('unavailable')
    if path == '/':
        if not _baidu_root_complete(meta, rows):
            return _snapshot('unavailable')
        return _read_entries(listing, '/', entries, metadata=meta)
    selected = next(((e, folder) for e, folder in entries if e['fid'] == path), None)
    if not selected:
        if not any(folder and path.startswith(e['fid'].rstrip('/') + '/') for e, folder in entries):
            return _snapshot('unavailable')
        parent = path.rsplit('/', 1)[0]
        selected = next(((e, folder) for e, folder in listing.directory(parent) if e['fid'] == path), None)
    if not selected:
        return _snapshot('unavailable')
    entry, folder = selected
    if not folder:
        return _single_file(entry)
    return _read_entries(listing, path, listing.directory(path), selected_name=entry['name'])


def registration_source(env, payload):
    if (not isinstance(payload, dict) or set(payload) != {'account_name', 'shareurl'}
            or not isinstance(payload['account_name'], str)):
        return _failure('Invalid registered source request', 400)
    parts, issue = _share_parts(payload['shareurl'])
    if issue:
        return _ok(_snapshot(issue))
    drive, share_id, code, fragment = parts
    adapter, resolved, error = _account(env, payload['account_name'])
    if error:
        return _ok(_snapshot('auth_required' if error[1] in (400, 404, 409) else 'unavailable'))
    if resolved != drive:
        return _ok(_snapshot('unavailable'))
    try:
        read = _baidu if drive == 'baidu' else _quark
        return _ok(read(adapter, share_id, code, fragment, monotonic() + SCAN_SECONDS))
    except _RemoteError as exc:
        return _ok(_snapshot('invalid' if exc.invalid else 'unavailable'))
    except Exception:
        return _ok(_snapshot('unavailable'))
