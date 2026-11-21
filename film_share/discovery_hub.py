"""Persistent, read-only orchestration for resource discovery.

The source adapter owns network safety and parsing.  This module owns the
short-lived cache, bounded fan-out, candidate identity, evidence retention and
source health records.  It deliberately never creates a transfer or sends a
message.
"""
import hashlib
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import resource_discovery
from .matching import normalize_title
from .share_identity import share_identity
from .web_store import WebStore


CACHE_TTL = 120
MAX_SOURCES = 20
MAX_WORKERS = 4
PAGE_SIZE = 20
SEARCH_ATTEMPTS = 2
SEARCH_RETRY_DELAY_SECONDS = 0.25
_DRIVES = {"baidu", "quark", "115", "123", "tianyi"}
_DRIVE_FILTERS = _DRIVES | {"transferable", "other"}
_RETRYABLE_SEARCH_ERRORS = {"network", "timeout", "unavailable", "channel_unavailable"}
_ERROR_CODES = {'unavailable', 'unsafe_url', 'disabled', 'unsupported_source', 'redirect', 'too_large',
                'encoding', 'content_type', 'blocked', 'challenge', 'invalid_page', 'invalid_source',
                'invalid_feed', 'invalid_keyword', 'unconfigured', 'auth_required', 'timeout', 'network',
                'channel_unavailable', 'invalid_response', 'cursor_expired', 'unsupported_page'}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def source_fingerprint(source):
    """Hash only public source configuration, never headers or credentials."""
    if not isinstance(source, dict):
        raise ValueError("资源来源格式不正确")
    defaults = {'id': '', 'name': '', 'url': '', 'kind': 'html', 'enabled': True,
                'search_param': 's', 'page_param': 'page', 'username': '', 'proxy_url': '', '_secret_revision': ''}
    values = {key: source.get(key, default) for key, default in defaults.items()}
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def canonical_candidate_key(url):
    """Return a stable identity while retaining the original evidence URL."""
    if not isinstance(url, str) or not url:
        return ""
    try:
        parsed = urlsplit(url)
        query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                 if not key.casefold().startswith("utm_")
                 and key.casefold() not in {"from", "ref", "source"}]
        return urlunsplit((parsed.scheme.lower(), (parsed.hostname or "").lower(),
                           parsed.path or "/", urlencode(sorted(query)), ""))
    except (TypeError, ValueError):
        return url


def _share_identity(value):
    """Return a cloud share identity including access parameters."""
    return share_identity(value)


class DiscoveryHub:
    def __init__(self, path):
        self.path = str(path)
        # Each process has its own bounded cache.  SQLite remains the durable
        # source of truth when the process restarts.
        self._cache = {}
        self._feed_cache = {}
        self._cache_lock = threading.Lock()
        self._search_locks = [threading.Lock() for _ in range(16)]
        self._feed_locks = [threading.Lock() for _ in range(16)]
        self._network_slots = threading.BoundedSemaphore(MAX_WORKERS)
        with WebStore(self.path):
            pass

    @staticmethod
    def _validate_sources(sources, *, enabled_only=True):
        if not isinstance(sources, (list, tuple)) or not 1 <= len(sources) <= MAX_SOURCES:
            raise ValueError("资源来源数量必须为 1–20 个")
        seen = set()
        result = []
        for source in sources:
            if not isinstance(source, dict) or not isinstance(source.get("id"), str):
                raise ValueError("资源来源格式不正确")
            identifier = source["id"]
            if not identifier or identifier in seen or (enabled_only and source.get("enabled") is not True):
                raise ValueError("请选择不重复的已启用资源来源")
            seen.add(identifier)
            result.append(dict(source))
        return result

    @staticmethod
    def _safe_item(source, item):
        if not isinstance(item, dict) or not isinstance(item.get("url"), str) or not item["url"]:
            return None
        url = item["url"]
        key = canonical_candidate_key(url)
        if not key:
            return None
        tags = item.get("tags", [])
        links = item.get("cloud_links", [])
        if not isinstance(tags, list):
            tags = []
        if not isinstance(links, list):
            links = []
        return {
            "candidate_key": key,
            "title": str(item.get("title", ""))[:300],
            "url": url[:4000],
            "source_id": source.get("id", ""),
            "source_name": str(source.get("name", ""))[:100],
            "poster_url": str(item.get("poster_url", ""))[:4000],
            "pub_date": str(item.get("pub_date", ""))[:200],
            "tags": [str(value)[:100] for value in tags[:100]],
            "cloud_links": [str(value)[:4000] for value in links[:20]],
            "cloud_type": str(item.get("cloud_type", ""))[:30],
            "description": str(item.get("description", ""))[:20000],
            "source_identity": [source.get('kind', 'html'), source.get('url', '').rstrip('/'), source.get('username', '')],
        }

    def _cache_get(self, key):
        with self._cache_lock:
            value = self._cache.get(key)
            if value and value[0] > time.monotonic():
                return json.loads(json.dumps(value[1], ensure_ascii=False)), True
            if value:
                self._cache.pop(key, None)
        return None, False

    def _cache_put(self, key, value):
        with self._cache_lock:
            # Keep a bounded process cache even when a caller rotates through
            # many source/keyword combinations.
            if len(self._cache) >= 256:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (time.monotonic() + CACHE_TTL,
                                json.loads(json.dumps(value, ensure_ascii=False)))

    def _record_health(self, source, status, code, elapsed):
        fingerprint = source_fingerprint(source)
        now = _now()
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute("SELECT * FROM resource_source_health WHERE source_id=? AND config_fingerprint=?",
                                  (source["id"], fingerprint)).fetchone()
            failures = (previous["consecutive_failures"] if previous else 0) + 1 if status == "error" else 0
            db.execute("""INSERT INTO resource_source_health
                (source_id,config_fingerprint,source_name,status,error_code,last_success_at,last_failure_at,
                 elapsed_ms,consecutive_failures,failure_count,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source_id,config_fingerprint) DO UPDATE SET
                source_name=excluded.source_name,status=excluded.status,error_code=excluded.error_code,
                last_success_at=excluded.last_success_at,last_failure_at=excluded.last_failure_at,
                elapsed_ms=excluded.elapsed_ms,consecutive_failures=excluded.consecutive_failures,
                failure_count=resource_source_health.failure_count + CASE WHEN excluded.status='error' THEN 1 ELSE 0 END,
                updated_at=excluded.updated_at""",
                       (source["id"], fingerprint, source.get("name", ""), status, code,
                        now if status == "available" else (previous["last_success_at"] if previous else None),
                        now if status == "error" else (previous["last_failure_at"] if previous else None),
                        elapsed, failures, 1 if status == "error" else 0, now))

    def _rss_feed(self, source):
        fingerprint = source_fingerprint(source)
        with self._feed_locks[hash(fingerprint) % len(self._feed_locks)]:
            with self._cache_lock:
                cached = self._feed_cache.get(fingerprint)
                if cached and cached[0] > time.monotonic():
                    return cached[1], True
            base, hosts = resource_discovery._source(source)
            fetched = resource_discovery._fetch(base, hosts)
            with self._cache_lock:
                if len(self._feed_cache) >= 16:
                    self._feed_cache.pop(next(iter(self._feed_cache)))
                self._feed_cache[fingerprint] = (time.monotonic() + CACHE_TTL, fetched)
            return fetched, False

    def _search_one(self, source, keyword, page):
        key = (source_fingerprint(source), keyword.strip(), page)
        with self._search_locks[hash(key) % len(self._search_locks)]:
            cached, hit = self._cache_get(key)
            if cached is not None:
                return cached, True, 0
            # Service adapters intentionally expose only their first page. Once
            # that source has reported completion, a later mixed-source request
            # should keep its completed state instead of turning it into an
            # unsupported-page error that hides other source results.
            if page > 1 and source.get('kind') in {'cloudsaver', 'pansou', 'pansousuo', 'net'}:
                first_key = (source_fingerprint(source), keyword.strip(), 1)
                first, _ = self._cache_get(first_key)
                if first is not None and first.get('has_more') is False:
                    result = {'items': [], 'page': page, 'next_page': None,
                              'has_more': False, 'completed': True}
                    self._cache_put(key, result)
                    return result, True, 0
            attempts = 0
            for attempt in range(1, SEARCH_ATTEMPTS + 1):
                attempts = attempt
                feed_cached = False
                try:
                    with self._network_slots:
                        if source.get("kind", "html") == "rss":
                            fetched, feed_cached = self._rss_feed(source)
                            result = resource_discovery.search(source, keyword, page=page, _fetched=fetched)
                        elif source.get('kind') == 'telegram':
                            from .telegram_discovery import search
                            result = search(source, keyword, page=page)
                        elif source.get('kind') in {'cloudsaver', 'pansou', 'pansousuo', 'net'}:
                            from .service_discovery import search
                            result = search(source, keyword, page=page)
                        else:
                            result = resource_discovery.search(source, keyword, page=page)
                except resource_discovery.DiscoveryError as error:
                    if error.code not in _RETRYABLE_SEARCH_ERRORS or attempt >= SEARCH_ATTEMPTS:
                        raise
                    time.sleep(SEARCH_RETRY_DELAY_SECONDS * attempt)
                    continue
                self._cache_put(key, result)
                return result, feed_cached, attempt
            raise RuntimeError("resource search retry loop exhausted")

    def _upsert(self, items):
        if not items:
            return []
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            with db:
                db.execute('BEGIN IMMEDIATE')
                for item in items:
                    previous = db.execute('SELECT tags,cloud_links FROM resource_candidates WHERE candidate_key=?',
                                          (item['candidate_key'],)).fetchone()
                    tags = list(dict.fromkeys((json.loads(previous['tags']) if previous else []) + item['tags']))[:200]
                    # Search summaries may contain fewer links than an inspected
                    # detail page. Keep previously observed public clues rather
                    # than treating an incomplete summary as a deletion proof.
                    links = list(dict.fromkeys((json.loads(previous['cloud_links']) if previous else []) + item['cloud_links']))[:400]
                    encoded_tags = json.dumps(tags, ensure_ascii=False)
                    encoded_links = json.dumps(links, ensure_ascii=False)
                    db.execute("""INSERT INTO resource_candidates
                        (candidate_key,title,url,source_id,source_name,poster_url,pub_date,tags,cloud_links,cloud_type)
                        VALUES (?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(candidate_key) DO UPDATE SET
                            title=excluded.title, url=excluded.url,
                            poster_url=CASE WHEN excluded.poster_url<>'' THEN excluded.poster_url ELSE resource_candidates.poster_url END,
                            pub_date=CASE WHEN excluded.pub_date<>'' THEN excluded.pub_date ELSE resource_candidates.pub_date END,
                            tags=CASE WHEN excluded.tags<>'[]' THEN excluded.tags ELSE resource_candidates.tags END,
                            cloud_links=CASE WHEN excluded.cloud_links<>'[]' THEN excluded.cloud_links ELSE resource_candidates.cloud_links END,
                            cloud_type=CASE WHEN excluded.cloud_type<>'' THEN excluded.cloud_type ELSE resource_candidates.cloud_type END,
                            last_seen_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')""",
                               (item["candidate_key"], item["title"], item["url"], item["source_id"],
                               item["source_name"], item["poster_url"], item["pub_date"], encoded_tags,
                                encoded_links, item["cloud_type"]))
                    row = db.execute("SELECT id FROM resource_candidates WHERE candidate_key=?",
                                     (item["candidate_key"],)).fetchone()
                    evidence = {key: item[key] for key in
                                ("title", "url", "poster_url", "pub_date", "tags", "cloud_links", "cloud_type", "description", "source_identity")}
                    # Keep the links observed in this fetch separate from the
                    # candidate's historical aggregate.  A source page may
                    # later point at a different work while the public row
                    # still needs its old evidence for audit/display.
                    evidence['observed_cloud_links'] = list(item['cloud_links'])
                    old_evidence = db.execute('''SELECT evidence FROM resource_candidate_evidence
                        WHERE candidate_id=? AND source_id=? AND source_url=?''',
                        (row[0], item['source_id'], item['url'])).fetchone()
                    if old_evidence:
                        # Legacy versions could leave a truncated evidence
                        # document behind. A bad historical row must not abort
                        # a fresh source result (and therefore an automatic
                        # replacement search); discard only the unusable
                        # historical enrichment and keep the current
                        # observation below.
                        try:
                            old = json.loads(old_evidence[0])
                        except (TypeError, ValueError):
                            old = {}
                        if not isinstance(old, dict):
                            old = {}
                        if (old.get('source_identity') == evidence['source_identity']
                                and normalize_title(evidence['title'])
                                and normalize_title(str(old.get('title', ''))) == normalize_title(evidence['title'])):
                            for field in ('description', 'poster_url', 'pub_date'):
                                if not evidence[field]:
                                    evidence[field] = old.get(field, '')
                            evidence['cloud_links'] = list(dict.fromkeys(old.get('cloud_links', []) + evidence['cloud_links']))[:400]
                    evidence = json.dumps(evidence, ensure_ascii=False)
                    db.execute("""INSERT INTO resource_candidate_evidence
                        (candidate_id,source_id,source_name,source_url,evidence)
                        VALUES (?,?,?,?,?) ON CONFLICT(candidate_id,source_id,source_url) DO UPDATE SET
                        source_name=excluded.source_name,evidence=excluded.evidence,
                        last_seen_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')""",
                               (row[0], item["source_id"], item["source_name"], item["url"], evidence))

    def _refresh_associations(self, registrations, row, current_links=None):
        """Project only exact registered evidence into a candidate row."""
        links = set(current_links if current_links is not None
                    else json.loads(row["cloud_links"] or "[]"))
        share_ids = {_share_identity(link) for link in links} - {""}
        matches = {}
        for share in share_ids:
            for match in registrations.get(share, {}).values():
                matches[match['work_key']] = match
        if len(matches) == 1:
            return next(iter(matches.values()))
        return {"ambiguous": True, "matches": list(matches.values())} if matches else None

    @staticmethod
    def _public_row(row, association=None):
        item = {
            "id": row["id"], "candidate_key": row["candidate_key"], "title": row["title"],
            "url": row["url"], "source_id": row["source_id"], "source_name": row["source_name"],
            "poster_url": row["poster_url"], "pub_date": row["pub_date"],
            "tags": json.loads(row["tags"] or "[]"), "cloud_links": json.loads(row["cloud_links"] or "[]"),
            "cloud_type": row["cloud_type"], "status": "registered" if association and not association.get('ambiguous') else row["status"],
            "first_seen_at": row["first_seen_at"], "last_seen_at": row["last_seen_at"],
        }
        if association:
            item["association"] = association
        return item

    def _read_items(self, rows):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            registrations = {}
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='discovered_resources' AND type='table'").fetchone():
                for resource in db.execute("SELECT payload FROM discovered_resources WHERE deleted_at IS NULL"):
                    payload = json.loads(resource[0])
                    work_key = payload.get('work_key')
                    if not work_key:
                        continue
                    for key in ('baidu_url', 'quark_url'):
                        value = payload.get(key, '')
                        if not value:
                            continue
                        share = _share_identity(value)
                        if share:
                            registrations.setdefault(share, {})[work_key] = {
                                'work_key': work_key, 'title': payload.get('title', ''), 'reason': 'registered_exact'}
            evidence_by_candidate = {}
            # Bounded batches avoid both an N+1 query per row and SQLite's
            # parameter limit. Registration URLs are indexed once above.
            for offset in range(0, len(rows), 500):
                identifiers = [row['id'] for row in rows[offset:offset + 500]]
                evidence = db.execute('''SELECT candidate_id,source_id,source_name,source_url,first_seen_at,last_seen_at,evidence
                    FROM resource_candidate_evidence WHERE candidate_id IN (%s) ORDER BY id''' %
                    ','.join('?' for _ in identifiers), identifiers)
                for entry in evidence:
                    item = dict(entry)
                    candidate_id = item.pop('candidate_id')
                    try:
                        stored = json.loads(item.pop('evidence') or '{}')
                    except (TypeError, ValueError):
                        stored = {}
                    item['_current_cloud_links'] = stored.get('observed_cloud_links', stored.get('cloud_links', []))
                    evidence_by_candidate.setdefault(candidate_id, []).append(item)
            result = []
            for row in rows:
                entries = evidence_by_candidate.get(row['id'], [])
                current_links = [link for entry in entries
                                 for link in entry.get('_current_cloud_links', [])]
                association = self._refresh_associations(registrations, row, current_links)
                item = self._public_row(row, association)
                item['sources'] = [{key: value for key, value in entry.items()
                                    if key != '_current_cloud_links'} for entry in entries]
                result.append(item)
            return result

    def remember_detail(self, source, detail):
        """Retain inspected links without registering a work or executing it."""
        url = detail.get('source_page', '')
        if not url:
            return
        links = [detail[key] for key in ('baidu_url', 'quark_url') if detail.get(key)]
        item = self._safe_item(source, {"url": url, "title": detail.get('title', ''),
                                       "poster_url": detail.get('poster_url', ''),
                                       "description": detail.get('description', ''),
                                       "cloud_links": links, "cloud_type": resource_discovery._cloud_type(links)})
        if item:
            self._upsert([item])

    def prefill(self, identifier, sources, *, source_id=None, source_url=None):
        """Build a registration draft using retained evidence, without I/O."""
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute('SELECT * FROM resource_candidates WHERE id=?', (identifier,)).fetchone()
            if row is None:
                raise ValueError('候选记录不存在')
            entries = list(db.execute('SELECT * FROM resource_candidate_evidence WHERE candidate_id=? ORDER BY id DESC', (identifier,)))
        source = entry = None
        for evidence in entries:
            if ((source_id is not None and evidence['source_id'] != source_id)
                    or (source_url is not None and evidence['source_url'] != source_url)):
                continue
            current = next((item for item in sources if item['id'] == evidence['source_id'] and item.get('enabled')), None)
            if current is not None:
                stored = json.loads(evidence['evidence'])
                identity = [current.get('kind', 'html'), current.get('url', '').rstrip('/'), current.get('username', '')]
                if (('source_identity' in stored or current.get('kind') in {'telegram', 'cloudsaver', 'pansou', 'pansousuo', 'net'})
                        and stored.get('source_identity') != identity):
                    continue
                # A changed service identity must not silently adopt its old
                # evidence. Public webpage sources still require domain checks.
                if current.get('kind') not in {'cloudsaver', 'pansou', 'pansousuo', 'net'}:
                    try:
                        resource_discovery._url(evidence['source_url'], resource_discovery.source_hosts(current))
                    except resource_discovery.DiscoveryError:
                        continue
                source, entry = current, evidence
                break
        if source is None:
            raise ValueError('候选来源已停用或删除，请先核对来源配置')
        detail = json.loads(entry['evidence'])
        description = detail.get('description') or detail.get('title') or row['title'] or '候选来源未提供说明，请手动核对。'
        # Use the evidence selected above. The candidate row intentionally
        # aggregates links from older sources, but a service identity change
        # must not carry an old share into a new registration draft.
        # ``cloud_links`` may contain the durable aggregate for a candidate.
        # Replacement must use only links observed in the selected evidence
        # fetch; otherwise an old share can be resurrected after a source page
        # changes.  Older rows do not have this field and safely fall back to
        # their retained evidence.
        links = detail.get('observed_cloud_links', detail.get('cloud_links', []))
        if not isinstance(links, list):
            links = []
        # Parse only local evidence text. No configured service or share URL is
        # visited and the result remains an unsubmitted draft.
        title = detail.get('title') or row['title'] or ''
        from .resource_progress import analyze
        shares = {'baidu_url': '', 'quark_url': ''}
        for link in links:
            try:
                value = resource_discovery._url(link, keep_fragment=True)
            except resource_discovery.DiscoveryError:
                continue
            key = {'pan.baidu.com': 'baidu_url', 'pan.quark.cn': 'quark_url'}.get(urlsplit(value).hostname)
            if key and not shares[key]:
                shares[key] = value
        return dict(source_id=source['id'], source_page=entry['source_url'], title=title[:200],
                    year=None, season=None, description=description[:20000], poster_url=detail.get('poster_url', ''),
                    baidu_folder='', quark_folder='', analysis=analyze(description[:20000]),
                    truncated=False, submitted=False, completion_verified=False, **shares)

    def search(self, sources, keyword, *, page=1, raise_single_error=False, fresh=False):
        if not isinstance(keyword, str) or not keyword.strip() or len(keyword) > 200:
            raise ValueError("搜索词长度为 1–200 字")
        if type(page) is not int or not 1 <= page <= resource_discovery.MAX_SEARCH_PAGE:
            raise ValueError(f"页码必须是 1–{resource_discovery.MAX_SEARCH_PAGE} 的整数")
        sources = self._validate_sources(sources)
        summaries, successful, failures, pagination = [], [], [], []
        started = {}

        def run(source):
            started[source["id"]] = time.monotonic()
            try:
                result, cached, attempts = self._search_one(source, keyword, page)
                items = [safe for raw in result.get("items", [])
                         if (safe := self._safe_item(source, raw)) is not None]
                return source, items, result, cached, attempts, None
            except resource_discovery.DiscoveryError as error:
                return source, [], {}, False, attempts if 'attempts' in locals() else SEARCH_ATTEMPTS, error.code if error.code in _ERROR_CODES else 'unavailable'
            except Exception:
                return source, [], {}, False, attempts if 'attempts' in locals() else 0, "unavailable"

        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(sources))) as executor:
            futures = [executor.submit(run, source) for source in sources]
            for future in as_completed(futures):
                source, items, result, cached, attempts, error = future.result()
                elapsed = max(0, round((time.monotonic() - started[source["id"]]) * 1000))
                if error:
                    failures.append((source, error))
                    self._record_health(source, "error", error, elapsed)
                    summaries.append({"source_id": source["id"], "source_name": source.get("name", ""),
                                      "status": "error", "count": 0, "error": error,
                                      "elapsed_ms": elapsed, "cached": False,
                                      "attempts": attempts, "retried": attempts > 1})
                else:
                    successful.extend(items)
                    pagination.append((result.get("has_more") is True, result.get("next_page")))
                    if not cached:
                        self._record_health(source, "available", "", elapsed)
                    summaries.append({"source_id": source["id"], "source_name": source.get("name", ""),
                                      "status": "available", "count": len(items), "error": "",
                                      "elapsed_ms": elapsed, "cached": cached,
                                      "attempts": attempts, "retried": attempts > 1})
        summaries.sort(key=lambda row: [source["id"] for source in sources].index(row["source_id"]))
        if raise_single_error and failures and not successful:
            source, code = failures[0]
            raise resource_discovery.DiscoveryError("资源来源读取失败，请稍后重试", code=code,
                                                    blocked=code in {"challenge", "unsafe_url", "blocked"})
        by_key = {}
        for item in successful:
            by_key.setdefault(item["candidate_key"], item)
        self._upsert(successful)
        if fresh:
            # ``_read_items`` intentionally exposes all retained evidence for
            # the candidate library.  Replacement must see only evidence
            # observed in this call, otherwise an older source row can
            # resurrect a stale share when several sources share one page.
            fresh_items = []
            fresh_seen = set()
            keys = list(dict.fromkeys(
                item['candidate_key'] for item in successful
                if isinstance(item, dict) and item.get('candidate_key')))
            with closing(sqlite3.connect(self.path, timeout=10)) as db:
                if keys:
                    ids = {row[0]: row[1] for row in db.execute(
                        "SELECT candidate_key,id FROM resource_candidates WHERE candidate_key IN (%s)" %
                        ','.join('?' * len(keys)), keys)}
                else:
                    ids = {}
            for item in successful:
                key = (item['candidate_key'], item.get('source_id', ''), item.get('url', ''))
                if key in fresh_seen:
                    continue
                fresh_seen.add(key)
                current = dict(item)
                current['id'] = ids.get(item['candidate_key'])
                current['sources'] = [{'source_id': item.get('source_id', ''),
                                       'source_name': item.get('source_name', ''),
                                       'source_url': item.get('url', '')}]
                fresh_items.append(current)
            selected = fresh_items
            has_more = any(item[0] for item in pagination)
            next_pages = [item[1] for item in pagination if isinstance(item[1], int) and item[1] > page]
            return {"items": selected, "page": page,
                    "next_page": min(next_pages) if next_pages else (page + 1 if has_more else None),
                    "has_more": has_more, "sources": summaries}
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            rows = list(db.execute("SELECT * FROM resource_candidates WHERE candidate_key IN (%s)" %
                                   (",".join("?" * len(by_key)) or "NULL"), list(by_key)))
        selected = self._read_items(rows)
        # Keep source search order while still returning durable candidate IDs.
        selected.sort(key=lambda item: list(by_key).index(item["candidate_key"]))
        has_more = any(item[0] for item in pagination)
        next_pages = [item[1] for item in pagination if isinstance(item[1], int) and item[1] > page]
        return {"items": selected, "page": page, "next_page": min(next_pages) if next_pages else (page + 1 if has_more else None),
                "has_more": has_more, "sources": summaries}

    def candidates(self, *, search="", drive="", status="", page=1, page_size=PAGE_SIZE):
        if not isinstance(search, str) or len(search) > 200:
            raise ValueError("候选查询参数不正确")
        if drive and drive not in _DRIVE_FILTERS:
            raise ValueError("网盘筛选参数不正确")
        if status and status not in {"new", "ignored", "registered"}:
            raise ValueError("候选状态参数不正确")
        if type(page) is not int or not 1 <= page <= 100000:
            raise ValueError("候选页码不正确")
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            rows = list(db.execute("SELECT * FROM resource_candidates ORDER BY last_seen_at DESC,id DESC"))
        items = self._read_items(rows)
        query = search.casefold()
        def matches(item):
            haystack = ' '.join([item['title'], item['url'], item['source_name'], *item['tags'],
                                 *(source['source_name'] for source in item.get('sources', []))]).casefold()
            drives = {item.get('cloud_type', '')}
            drives.update(resource_discovery._cloud_type([link]) for link in item['cloud_links'])
            transferable = bool(drives & {"baidu", "quark"})
            drive_match = (
                drive in ("", None)
                or (drive == "transferable" and transferable)
                or (drive == "other" and not transferable)
                or (drive not in ("transferable", "other") and drive in drives)
            )
            return ((not query or query in haystack)
                    and drive_match
                    and (not status or item['status'] == status))
        items = [item for item in items
                 if matches(item)]
        start = (page - 1) * page_size
        return {"items": items[start:start + page_size], "total": len(items), "page": page, "page_size": page_size}

    def set_status(self, identifier, status):
        if type(identifier) is not int or identifier < 1 or status not in {"new", "ignored"}:
            raise ValueError("候选状态参数不正确")
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            if db.execute("UPDATE resource_candidates SET status=? WHERE id=?", (status, identifier)).rowcount != 1:
                raise ValueError("候选记录不存在")
            row = db.execute("SELECT * FROM resource_candidates WHERE id=?", (identifier,)).fetchone()
        return self._read_items([row])[0]

    def check_source(self, source, *, persist=False, saved_sources=None):
        fingerprint = source_fingerprint(source)
        started = time.monotonic()
        status, code = "available", ""
        try:
            with self._network_slots:
                if source.get('kind') == 'telegram':
                    from .telegram_discovery import probe
                elif source.get('kind') in {'cloudsaver', 'pansou', 'pansousuo', 'net'}:
                    from .service_discovery import probe
                else:
                    probe = resource_discovery.probe
                probe({**source, 'enabled': True})
        except resource_discovery.DiscoveryError as error:
            status, code = "error", error.code if error.code in _ERROR_CODES else 'unavailable'
        except Exception:
            status, code = "error", "unavailable"
        elapsed = max(0, round((time.monotonic() - started) * 1000))
        saved = False
        if persist:
            if saved_sources is None:
                saved = True
            else:
                saved = any(item.get("id") == source.get("id") and source_fingerprint(item) == fingerprint
                            for item in saved_sources)
        if persist and saved:
            self._record_health(source, status, code, elapsed)
        return {"source_id": source.get("id", ""), "source_name": source.get("name", ""),
                "status": status, "error_code": code, "elapsed_ms": elapsed,
                "config_fingerprint": fingerprint}

    def health(self, sources):
        if sources == [] or sources == ():
            return {"items": []}
        sources = self._validate_sources(sources, enabled_only=False)
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            items = []
            for source in sources:
                fingerprint = source_fingerprint(source)
                row = db.execute("SELECT * FROM resource_source_health WHERE source_id=? AND config_fingerprint=?",
                                 (source["id"], fingerprint)).fetchone()
                if row:
                    item = {"source_id": source["id"], "source_name": source.get("name", ""),
                            "status": row["status"], "error_code": row["error_code"],
                            "last_success_at": row["last_success_at"], "last_failure_at": row["last_failure_at"],
                            "elapsed_ms": row["elapsed_ms"], "consecutive_failures": row["consecutive_failures"],
                            "failure_count": row["failure_count"],
                            "config_fingerprint": fingerprint}
                else:
                    item = {"source_id": source["id"], "source_name": source.get("name", ""), "status": "unknown",
                            "error_code": "", "last_success_at": None, "last_failure_at": None,
                            "elapsed_ms": 0, "consecutive_failures": 0, "config_fingerprint": fingerprint}
                    item['failure_count'] = 0
                items.append(item)
        return {"items": items}
