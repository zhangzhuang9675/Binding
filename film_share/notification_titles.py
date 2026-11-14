"""Resolve display titles without changing work identities or cloud names."""
import sqlite3
from contextlib import closing
from pathlib import Path

from .models import Drive, Folder


def notification_title(catalog_titles, core_path, service, fallback, drives, db):
    """Read metadata using the queue transaction; never take another write lock.

    An explicit title on one drive also names the paired drive's notification.
    Multiple explicit titles must agree. Without an override, the actual folder
    name is the default; differing directory names need an administrator choice.
    """
    customized, defaults = set(), set()
    with closing(sqlite3.connect(Path(core_path).resolve().as_uri() + '?mode=ro', uri=True)) as core:
        for target in drives:
            drive, account, path = (target.get(key) for key in ('drive', 'account', 'path'))
            if drive not in ('baidu', 'quark') or not isinstance(account, str) or not isinstance(path, str):
                raise ValueError('作品的目标目录信息不完整，请核对追更配置')
            remote = [Folder(Drive(row[0]), *row[1:]) for row in db.execute('''
                SELECT f.drive,f.account,f.fid,f.name,f.path FROM remote_folders f
                JOIN remote_accounts a ON (f.service=a.service AND f.drive=a.drive AND f.account=a.account
                                           AND f.account_fingerprint=a.account_fingerprint)
                WHERE f.service=? AND f.drive=? AND f.account=?
                  AND a.present=1 AND a.enabled=1 AND a.linked=1''', (service, drive, account))]
            ids = {f.folder_id for f in remote}
            imported = [Folder(Drive(row[0]), *row[1:]) for row in core.execute(
                'SELECT drive,account,folder_id,name,path FROM folders WHERE drive=? AND account=? AND path=?',
                (drive, account, path)) if row[2] not in ids]
            folders = [f for f in (*remote, *imported) if f.path == path]
            if len(folders) > 1:
                raise ValueError('作品目录存在多个标识，请同步仓库并核对正式片名')
            if folders:
                metadata = catalog_titles.metadata(service, folders[0], db=db)
                title = metadata['formal_title']
                (customized if metadata['title_customized'] else defaults).add(title)
            else:
                # A task's destination can be verified before its index scan.
                # Its exact path supplies the default, never a fuzzy title match.
                title = path.rstrip('/').rsplit('/', 1)[-1]
                if title:
                    defaults.add(title)
    if len(customized) > 1:
        raise ValueError('同一作品的正式片名不一致，请到作品仓库修改为统一片名后重试')
    if customized:
        return next(iter(customized))
    if len(defaults) > 1:
        raise ValueError('同一作品的网盘目录名称不一致，请到作品仓库设置统一正式片名后重试')
    return next(iter(defaults), fallback)
