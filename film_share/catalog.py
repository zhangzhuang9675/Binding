"""Shared validation for the CLI and web catalog."""
import hashlib
import json

from .matching import normalize_title
from .models import Drive, Folder, Work
from .catalog_titles import auto_formal_title


def work_from_fields(title, year=None, season=None) -> Work:
    if not isinstance(title, str) or not normalize_title(title):
        raise ValueError("作品名称不能为空")
    if year is not None and (type(year) is not int or not 1800 <= year <= 2200):
        raise ValueError("年份超出有效范围")
    if season is not None and (type(season) is not int or season < 1):
        raise ValueError("季数必须大于零")
    title = title.strip()
    identity = json.dumps([normalize_title(title), year, season], ensure_ascii=False)
    return Work("work:" + hashlib.sha256(identity.encode()).hexdigest()[:24], title, year, season)


def parse_inventory(data) -> list[Folder]:
    try:
        if not isinstance(data, list):
            raise ValueError
        result = []
        for item in data:
            fields = ("drive", "account", "folder_id", "name", "path")
            if not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key].strip() for key in fields):
                raise ValueError
            if not item["path"].startswith("/"):
                raise ValueError
            result.append(Folder(Drive(item["drive"]), item["account"], item["folder_id"], item["name"], item["path"]))
        return result
    except (ValueError, KeyError, TypeError):
        raise ValueError("仓库清单格式不正确，需要包含 drive/account/folder_id/name/path 的数组") from None


def directory_children(folders, parent='/', search='', metadata=None, *, work_times=None):
    """Return one directory level; preserve ancestor branches of search hits."""
    prefix = parent.rstrip('/') + '/'
    concrete = {f.path: f for f in folders}
    children = {}
    visible = set()
    query = search.casefold()
    metadata = metadata or {}

    def title_data(folder):
        data = metadata.get((str(folder.drive), folder.account, folder.folder_id, folder.path), {
            'formal_title': auto_formal_title(folder.name) or folder.name,
            'title_customized': False, 'title_revision': 0})
        if data['title_customized']:
            return {**data, 'display_title': data['formal_title']}
        default_title = auto_formal_title(data['formal_title']) or data['formal_title']
        return {**data, 'formal_title': default_title, 'display_title': default_title}

    def matches(folder):
        return (query in folder.name.casefold() or query in folder.path.casefold()
                or query in title_data(folder)['formal_title'].casefold()
                or query in title_data(folder)['display_title'].casefold())

    for folder in folders:
        if not folder.path.startswith(prefix):
            continue
        rest = folder.path[len(prefix):]
        if not rest:
            continue
        name = rest.split('/', 1)[0]
        path = prefix + name
        actual = concrete.get(path)
        row = children.setdefault(path, {
            'name': actual.name if actual else name, 'path': path,
            'folder_id': actual.folder_id if actual else '',
            'has_children': False,
            'matched': bool(query and actual and matches(actual)),
            **(title_data(actual) if actual else {
                'formal_title': auto_formal_title(name) or name,
                'display_title': auto_formal_title(name) or name,
                'title_customized': False, 'title_revision': 0}),
        })
        if not query or matches(folder):
            visible.add(path)
        if folder.latest_file_ms is not None:
            row['latest_file_ms'] = max(row.get('latest_file_ms', 0), folder.latest_file_ms)
        if '/' in rest:
            row['has_children'] = True
    if work_times is not None:
        for row in children.values():
            if 'latest_file_ms' in row:
                title = row['display_title']
                work_times[title] = max(work_times.get(title, 0), row['latest_file_ms'])
    return sorted((children[path] for path in visible), key=lambda row: (row['name'].casefold(), row['path']))
