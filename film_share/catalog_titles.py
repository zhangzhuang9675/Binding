"""Administrator display titles, separate from the original cloud directory names."""
from contextlib import closing
from pathlib import Path
import sqlite3
import unicodedata


def valid_title(value):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 200
            or any(unicodedata.category(char) in ('Cc', 'Cs', 'Zl', 'Zp') for char in value)):
        raise ValueError('正式片名需要 1–200 个字符，不能包含换行或控制字符')
    return value.strip()


class CatalogTitles:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS catalog_titles (
                service TEXT NOT NULL, drive TEXT NOT NULL, account TEXT NOT NULL,
                folder_id TEXT NOT NULL, path TEXT NOT NULL, title TEXT,
                revision INTEGER NOT NULL CHECK(revision >= 0),
                PRIMARY KEY(service,drive,account,folder_id,path))''')

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def identity(folder):
        return str(folder.drive), folder.account, folder.folder_id, folder.path

    @staticmethod
    def _metadata(folder, stored):
        return {'formal_title': stored[0] if stored and stored[0] is not None else folder.name,
                'title_customized': bool(stored and stored[0] is not None),
                'title_revision': stored[1] if stored else 0}

    def metadata(self, service, folder, db=None):
        # Never migrate/open WebStore here: notification callers may already own
        # the write reservation and must read from the very same transaction.
        if db is None:
            with closing(self.connect()) as connection:
                return self.metadata(service, folder, db=connection)
        stored = db.execute('''SELECT title,revision FROM catalog_titles
            WHERE service=? AND drive=? AND account=? AND folder_id=? AND path=?''',
            (service, *self.identity(folder))).fetchone()
        return self._metadata(folder, stored)

    def metadata_many(self, service, folders):
        with closing(self.connect()) as db:
            stored = {tuple(row[:4]): tuple(row[4:]) for row in db.execute(
                'SELECT drive,account,folder_id,path,title,revision FROM catalog_titles WHERE service=?', (service,))}
        return {self.identity(folder): self._metadata(folder, stored.get(self.identity(folder))) for folder in folders}

    def save(self, service, folder, title, revision):
        if type(revision) is not int or not 0 <= revision < 9007199254740991:
            raise ValueError('正式片名版本不正确，请刷新目录后重试')
        if title is not None:
            title = valid_title(title)
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            current = self.metadata(service, folder, db=db)
            if current['title_revision'] != revision:
                raise ValueError('正式片名已被修改，请刷新目录后重新编辑')
            db.execute('''INSERT INTO catalog_titles(service,drive,account,folder_id,path,title,revision)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(service,drive,account,folder_id,path)
                DO UPDATE SET title=excluded.title,revision=excluded.revision''',
                (service, *self.identity(folder), title, revision + 1))
            return self.metadata(service, folder, db=db)
