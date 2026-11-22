"""Administrator display titles, separate from the original cloud directory names."""
from contextlib import closing
from pathlib import Path
import sqlite3
import unicodedata
import re


_MEDIA_TAG = re.compile(
    r'(?:2160p|1080p|720p|4k|8k|web[-_. ]?dl|bluray|blu-ray|h\.?264|h\.?265|x\.?264|x\.?265|10bit|hdr|aac|mkv|mp4)',
    re.IGNORECASE)


def _is_latin_letter(char):
    return unicodedata.category(char).startswith('L') and 'LATIN' in unicodedata.name(char, '')


def _has_non_latin_letter(value):
    return any(unicodedata.category(char).startswith('L') and not _is_latin_letter(char)
               for char in value)


def auto_formal_title(value):
    """Return a safe display/grouping title for an uncustomized directory name."""
    if not isinstance(value, str):
        return ''
    source = _MEDIA_TAG.sub(' ', unicodedata.normalize('NFKC', value).strip())
    if not source or not _has_non_latin_letter(source):
        return source
    tokens = []
    for token in re.split(r'\s+', source):
        contains_non_latin = _has_non_latin_letter(token)
        contains_latin = any(_is_latin_letter(char) for char in token)
        if not contains_non_latin and contains_latin:
            continue
        cleaned = ''.join(char for char in token
                          if not _is_latin_letter(char)
                          and unicodedata.category(char)[0] not in ('P', 'S')
                          and char not in '丨｜')
        if cleaned:
            tokens.append(cleaned)
    return ' '.join(tokens).strip() or source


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
                customized INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(service,drive,account,folder_id,path))''')
            # Older installations used NULL to mean the automatically derived
            # title and a non-NULL value for an administrator override.  Keep
            # those records readable while adding an explicit marker so a
            # cleaned default title can be persisted without being mistaken
            # for a manual override.
            columns = {row[1] for row in db.execute('PRAGMA table_info(catalog_titles)')}
            if 'customized' not in columns:
                db.execute('ALTER TABLE catalog_titles ADD COLUMN customized INTEGER NOT NULL DEFAULT 1')
                db.execute('UPDATE catalog_titles SET customized=0 WHERE title IS NULL')
            else:
                db.execute('UPDATE catalog_titles SET customized=CASE WHEN title IS NULL THEN 0 ELSE 1 END '
                           'WHERE customized IS NULL')

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def identity(folder):
        return str(folder.drive), folder.account, folder.folder_id, folder.path

    @staticmethod
    def _default_title(folder):
        return auto_formal_title(folder.name) or folder.name

    @staticmethod
    def _metadata(folder, stored):
        default_title = CatalogTitles._default_title(folder)
        customized = bool(stored and (stored[2] if len(stored) > 2 else stored[0] is not None))
        return {'formal_title': stored[0] if customized and stored[0] is not None else default_title,
                'title_customized': customized,
                'title_revision': stored[1] if stored else 0}

    def metadata(self, service, folder, db=None):
        # Never migrate/open WebStore here: notification callers may already own
        # the write reservation and must read from the very same transaction.
        if db is None:
            with closing(self.connect()) as connection:
                return self.metadata(service, folder, db=connection)
        stored = db.execute('''SELECT title,revision,customized FROM catalog_titles
            WHERE service=? AND drive=? AND account=? AND folder_id=? AND path=?''',
            (service, *self.identity(folder))).fetchone()
        return self._metadata(folder, stored)

    def metadata_many(self, service, folders):
        with closing(self.connect()) as db:
            stored = {tuple(row[:4]): tuple(row[4:]) for row in db.execute(
                'SELECT drive,account,folder_id,path,title,revision,customized FROM catalog_titles WHERE service=?', (service,))}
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
            default_title = self._default_title(folder)
            # Any non-empty value supplied by an administrator is an explicit
            # override, including a value that currently equals the automatic
            # title.  That choice must survive a later directory rescan.
            customized = int(title is not None)
            stored_title = title if customized else default_title
            db.execute('''INSERT INTO catalog_titles(service,drive,account,folder_id,path,title,revision,customized)
                VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(service,drive,account,folder_id,path)
                DO UPDATE SET title=excluded.title,revision=excluded.revision,customized=excluded.customized''',
                (service, *self.identity(folder), stored_title, revision + 1, customized))
            return self.metadata(service, folder, db=db)
