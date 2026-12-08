"""Refresh registration display fields from the registered source shares."""
import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone

from .cas_client import CasClient, CasError
from .remote_library import service_identity
from .registration_lifecycle import source_completion_transition
from .registration_schedule import restore_readable_sources
from .resources import ordered_drive_sources
from .source_link_status import _resolve
from .source_progress import extract_source_progress


SYNC_INTERVAL = 30 * 60
RETRY_INTERVAL = 10 * 60
NUMBER_TEXT = r'[0-9零〇一二两三四五六七八九十百千]+'
LATEST_TEXT = rf'(?:已更新\s*(?:至|到)?|更新\s*(?:至|到)|更至)\s*第?\s*{NUMBER_TEXT}\s*'
TOTAL_TEXT = rf'(?:总共|总计|共计|共|全)\s*{NUMBER_TEXT}\s*'


def _urls(row):
    links = [s['url'] for s in row.get('source_links') or [] if s.get('url')]
    links.extend(row[d + '_url'] for d in ('baidu', 'quark') if row.get(d + '_url'))
    return sorted(set(links))


def _scope(row):
    identity = ['share-progress-v1', row['work_key'], row['title'], row.get('year'), row.get('season'), _urls(row)]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def _description(original, progress):
    text = original or ''
    for field, pattern, prefix in (('note_latest', LATEST_TEXT, '更新至第'), ('note_total', TOTAL_TEXT, '共')):
        if field not in progress:
            continue
        number, unit = progress[field]
        phrase = f'{prefix}{number}{unit}'
        match = pattern + unit
        if field == 'note_total':
            match += rf'|{NUMBER_TEXT}\s*{unit}\s*全'
        found = list(re.finditer(match, text))
        if len(found) == 1 and not re.search(r'(?:预计|计划|尚未|并非|不是|未能|无法|未)\s*$',
                                             text[:found[0].start()]):
            text = text[:found[0].start()] + phrase + text[found[0].end():]
        elif phrase not in text:
            text = '，'.join(filter(None, (text, phrase)))
    note = progress.get('source_note')
    if note and note not in text:
        text = ' · '.join(filter(None, (text, note)))
    return text


def _combine(previous, claims, raw, *, all_read):
    """Merge independent fields. A failed or less informative source cannot clear them."""
    progress = dict(previous)
    seasons = {c['season'] for c in claims if c.get('season') is not None}
    scope_evidence = any(c.get('last_file') is not None or c.get('series_status') for c in claims)
    if len(seasons) > 1:
        if scope_evidence:
            progress['conflicting_seasons'] = True
        return progress, False
    season = next(iter(seasons), None)
    if season and previous.get('season') not in (None, season):
        if not all_read:
            if scope_evidence:
                progress['conflicting_seasons'] = True
            return progress, False
        previous = {}
        progress = {}
    if season and all_read:
        progress.pop('conflicting_seasons', None)
    states = {c['series_status'] for c in claims if c.get('series_status')}
    if states:
        progress['series_status'] = next(iter(states)) if len(states) == 1 else 'unknown'
    notes = {c['note'] for c in claims if c.get('note')}
    note_observed = len(notes) == 1
    if note_observed:
        progress['source_note'] = next(iter(notes))
    units = {c['unit'] for c in claims if c.get('unit') in ('集', '期')
             and (c.get('latest_episode') is not None or c.get('total_episodes') is not None)}
    if len(units) != 1:
        if len(units) > 1:
            progress['conflicting_units'] = True
        return progress, note_observed or bool(states)
    unit = units.pop()
    if any(previous[k][1] != unit for k in ('latest', 'total') if k in previous):
        if scope_evidence:
            progress['conflicting_units'] = True
        return progress, note_observed
    claims = [c for c in claims if c.get('unit') == unit]
    latest = max((c['latest_episode'] for c in claims if c.get('latest_episode') is not None), default=None)
    totals = {c['total_episodes'] for c in claims if c.get('total_episodes') is not None}
    total = next(iter(totals)) if len(totals) == 1 else None
    if all_read:
        progress.pop('conflicting_units', None)
    if totals:
        if len(totals) > 1:
            progress['conflicting_totals'] = True
        elif all_read:
            progress.pop('conflicting_totals', None)
    highest_file = max((c['last_file'] for c in claims if c.get('last_file') is not None), default=None)
    if highest_file is not None:
        progress['last_file'] = [highest_file, unit]
    parts = dict(progress.get('segmented', {}))
    for claim in claims:
        for key, value in claim.get('segmented', {}).items():
            parts[key] = ''.join(p for p in '上中下' if p in value or p in parts.get(key, ''))
    if parts:
        progress['segmented'] = parts
    baseline = raw.get('analysis') or {}
    old_latest = previous.get('latest', [baseline.get('latest_episode')])[0]
    if latest is not None and old_latest is not None and latest < old_latest and (
            not all_read or any(c.get('latest_episode') is None for c in claims)):
        latest = None
    if total is not None and total < (latest if latest is not None else old_latest or 0):
        total = None
    for field, key, value in (('latest', 'latest_episode', latest), ('total', 'total_episodes', total)):
        if value is None:
            continue
        progress[field] = [value, unit]
        if season:
            progress['season'] = season
        # File names can establish the number alone. Change the written note
        # only if there was also an explicit, matching progress claim.
        if any(c.get(key) == value and _mentions(c.get('description'), field, value, unit) for c in claims):
            progress['note_' + field] = [value, unit]
    return progress, note_observed or latest is not None or total is not None


def _mentions(description, field, value, unit):
    if not description:
        return False
    if field == 'latest':
        pattern = rf'(?:更新\s*(?:至|到)|更至|已更新\s*(?:至|到)?)\s*第?\s*0*{value}\s*{unit}'
    else:
        pattern = rf'(?:共|总计|全)\s*0*{value}\s*{unit}|(?<!\d)0*{value}\s*{unit}\s*全'
    return re.search(pattern, description) is not None


class RegistrationSync:
    def __init__(self, app, client_factory=CasClient, *, owned=None):
        self.app = app
        self.client_factory = client_factory
        self.owned = owned
        self.halt = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self.owned_wake = threading.Event()
        self.owned_thread = None

    def project(self, service, resources):
        if not resources or not service:
            return {}
        indexed = {r['id']: r for r in resources}
        with closing(self.app.resources.connect()) as db:
            records = db.execute('''SELECT * FROM registration_source_sync WHERE service=?
                AND resource_id IN (SELECT value FROM json_each(?))''', (service, json.dumps(list(indexed)))).fetchall()
        result = {}
        for record in records:
            row = indexed[record['resource_id']]
            values = json.loads(record['progress'])
            if not values or _scope(row) != record['scope']:
                continue
            projected = {'observed_at': record['observed_at']}
            for key in ('series_status', 'last_file', 'segmented', 'conflicting_units', 'conflicting_totals',
                        'conflicting_seasons'):
                if key in values:
                    projected[key] = values[key]
            if transition := values.get('completion_transition'):
                try:
                    edited = datetime.fromisoformat(row.get('series_status_updated_at') or row['updated_at'])
                    if edited.tzinfo is None:
                        edited = edited.replace(tzinfo=timezone.utc)
                    projected['new_completion'] = transition > edited.timestamp()
                except (ValueError, TypeError):
                    pass
            if values.get('season'):
                projected['season'] = values['season']
            for field, key in (('latest', 'latest_episode'), ('total', 'total_episodes')):
                if field in values:
                    projected[key], projected[field + '_unit'] = values[field]
            if any(k in values for k in ('note_latest', 'note_total', 'source_note')):
                projected['description'] = _description(row.get('description'), values)
            result[row['id']] = projected
        return result

    def cycle(self):
        credentials = self.app.credentials()
        service = service_identity(*credentials)
        if not service:
            return
        with closing(self.app.resources.connect()) as db:
            saved = {r['resource_id']: r for r in db.execute(
                'SELECT * FROM registration_source_sync WHERE service=?', (service,))}
        client = None
        for row in self.app.resources.all():
            if self.halt.is_set() or self.app.credentials() != credentials:
                break
            if not row.get('work_key'):
                continue
            prior = saved.get(row['id'])
            scope = _scope(row)
            if prior and prior['scope'] != scope:
                prior = None
            if (prior and prior['resource_version'] == row['updated_at'] and time.time() < prior['next_check']):
                continue
            if client is None:
                client = self.client_factory(*credentials)
            try:
                self._sync_row(row, prior, scope, service, credentials, client)
            except (ValueError, TypeError, KeyError):
                logging.getLogger(__name__).warning('登记 #%s 的来源数据格式无法识别', row['id'])

    def _sync_row(self, row, prior, scope, service, credentials, client):
        started = time.time()
        targets = [{'resource_id': row['id'], 'url': url} for url in _urls(row)]
        if not targets:
            return
        data = {}
        def resolve():
            nonlocal data
            data = client.read_data()
            with closing(self.app.resources.connect()) as db:
                return list(_resolve(self.app, targets, data, db, prefer_linked=True))

        claims = []
        readable = set()
        # A provider-confirmed dead backup contributes no publication evidence when
        # its primary for this drive was read. Timeouts and unread primaries remain unknown.
        primary = {}
        for drive in ('baidu', 'quark'):
            ordered = ordered_drive_sources(row, drive)
            if ordered:
                primary.update((s['url'], ordered[0]['url']) for s in ordered)
        read_urls = set()
        invalid_backups = set()
        all_read = True
        try:
            sources = resolve()
            for source in sources:
                if self.halt.is_set():
                    return
                if isinstance(source, str):
                    all_read = False
                    continue
                _, account, _, url = source
                try:
                    snapshot = client.registration_source(account, url)
                except (CasError, OSError):
                    all_read = False
                    continue
                if snapshot.get('state') == 'invalid' and url in primary and primary[url] != url:
                    invalid_backups.add(url)
                    continue
                if snapshot.get('state') != 'available' or snapshot.get('complete') is not True:
                    all_read = False
                    continue
                claim = extract_source_progress(row, snapshot, trusted_registration_source=True)
                claims.append(claim)
                if claim.get('last_file'):
                    readable.add(source)
                if claim.get('last_file') is not None or claim.get('series_status'):
                    read_urls.add(url)
            if claims:
                try:
                    if sources != resolve():
                        return
                except (CasError, OSError):
                    return
                if readable and not self.halt.is_set() and self.app.credentials() == credentials:
                    try:
                        restore_readable_sources(self.app, client, service, row, data, readable)
                    except (CasError, OSError):
                        all_read = False
        except (CasError, OSError):
            all_read = False
        if self.halt.is_set() or self.app.credentials() != credentials:
            return
        previous = json.loads(prior['progress']) if prior else {}
        # A readable share that exposes no usable number is also missing evidence.
        readable_progress = all(c.get('latest_episode') is not None for c in claims)
        usable_sources_read = all_read and all(primary[url] in read_urls for url in invalid_backups)
        values, observed = _combine(previous, claims, row, all_read=usable_sources_read and readable_progress)
        source_completion_transition(row, previous, values, claims, started, usable_sources_read)
        now = time.time()
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec='seconds') if observed else (
            prior['observed_at'] if prior else None)
        with closing(self.app.resources.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute('SELECT updated_at FROM discovered_resources WHERE id=? AND deleted_at IS NULL',
                                (row['id'],)).fetchone()
            if not active or active[0] != row['updated_at']:
                return
            next_check = now + (SYNC_INTERVAL if usable_sources_read else RETRY_INTERVAL)
            serialized = json.dumps(values, ensure_ascii=False)
            if prior and values == previous:
                refreshed = db.execute('''UPDATE registration_source_sync SET resource_version=?,checked_at=?,
                    next_check=?,observed_at=? WHERE resource_id=? AND service=? AND scope=? AND progress=?
                    AND checked_at<=?''', (row['updated_at'], started, next_check, stamp, row['id'],
                    service, scope, prior['progress'], started))
                if refreshed.rowcount:
                    return
            db.execute('''INSERT INTO registration_source_sync
                (resource_id,service,scope,resource_version,checked_at,next_check,observed_at,progress)
                VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(resource_id) DO UPDATE SET service=excluded.service,
                scope=excluded.scope, resource_version=excluded.resource_version, checked_at=excluded.checked_at,
                next_check=excluded.next_check, observed_at=excluded.observed_at, progress=excluded.progress
                WHERE excluded.checked_at >= registration_source_sync.checked_at''',
                (row['id'], service, scope, row['updated_at'], started,
                 next_check, stamp, serialized))

    def _run(self):
        while not self.halt.is_set():
            self.wake.clear()
            try:
                self.cycle()
            except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                logging.getLogger(__name__).warning('本轮登记来源同步未完成，稍后重试')
            self.wake.wait(60)

    def _run_owned(self):
        first_pass = True
        while not self.halt.is_set():
            self.owned_wake.clear()
            try:
                self.owned.cycle(self.halt, force=first_pass)
            except (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                logging.getLogger(__name__).warning('本轮登记网盘进度同步未完成，稍后重试')
            first_pass = False
            self.owned_wake.wait(60)

    def start(self):
        if not self.thread or not self.thread.is_alive():
            self.halt.clear()
            self.thread = threading.Thread(target=self._run, daemon=True, name='binding-registration-sync')
            self.thread.start()
        if self.owned and (not self.owned_thread or not self.owned_thread.is_alive()):
            self.owned_thread = threading.Thread(target=self._run_owned, daemon=True, name='binding-owned-sync')
            self.owned_thread.start()

    def stop(self):
        self.halt.set()
        self.wake.set()
        self.owned_wake.set()
        if self.owned_thread:
            self.owned_thread.join(timeout=2)
        if self.thread:
            self.thread.join(timeout=2)
