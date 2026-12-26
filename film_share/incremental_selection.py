"""Select missing numbered main videos for one confirmed source and destination."""
import re
from collections import defaultdict

from .episodes import MAX_EPISODES
from .numbered_release import numbered_release, owned_stem
from .owned_progress import _aliases, _ENGLISH, _instalment, _PACK, _seasons, _VIDEO
from .source_progress import (
    _CLAIM, _DATE, _EXTRA, _FULL, _identity, _INDEX, _may_be_share_alias, _norm, _number, _QUALITY, _UNSAFE,
)

_PROMO = re.compile(r'精彩集锦|精剪|混剪|宣传片|发布会|片头曲|片尾曲|主题曲|预热|抢先版|'
                   r'(?<![a-z])(?:preview|bts|highlights?|clips?)(?![a-z])', re.I)
_YEAR = re.compile(r'(?<!\d)((?:19|20)\d{2})(?!\d)')


def _segments(path):
    if (not isinstance(path, str) or not path or '\\' in path or any(ord(c) < 32 for c in path)
            or any(part in ('', '.', '..') for part in path.split('/'))):
        raise ValueError('无法核对文件路径')
    return path.split('/')


def _files(snapshot, root=None):
    if (not isinstance(snapshot, dict) or snapshot.get('complete') is not True
            or not isinstance(snapshot.get('files'), list)
            or snapshot.get('state', 'available') not in ('available', 'empty')):
        raise ValueError('网盘目录未完整读取')
    seen = set()
    videos = []
    for row in snapshot['files']:
        if not isinstance(row, dict) or not isinstance(row.get('path'), str):
            raise ValueError('网盘条目未完整读取')
        path = row['path']
        if root is not None:
            if not path.startswith(root + '/'):
                raise ValueError('目录与登记不一致')
            path = path[len(root) + 1:]
        segments = _segments(path)
        if path in seen or segments[-1] != row.get('name'):
            raise ValueError('网盘文件路径不明确')
        seen.add(path)
        if not _VIDEO.search(segments[-1]):
            continue
        names = [_norm(part) for part in segments]
        if any(_EXTRA.search(s) or _UNSAFE.search(s) or _PROMO.search(s) for s in names):
            continue
        videos.append((row, names[:-1], names[-1].rsplit('.', 1)[0]))
    return videos


def _registered_season(resource, folder):
    season = resource.get('season')
    if season is not None and (type(season) is not int or season < 1):
        raise ValueError('登记季数不明确')
    scopes = _seasons(folder) | _seasons(_norm(resource.get('title')))
    if season:
        scopes.add(season)
    if len(scopes) > 1 or None in scopes:
        raise ValueError('登记与目标目录的季数不一致')
    return next(iter(scopes), None)


def _wrong_edition(text, aliases, year):
    if not year:
        return False
    text = _DATE.sub('', text)
    for match in _YEAR.finditer(text):
        if match[1] != str(year) and _identity(text[:match.start()], aliases) == 'work':
            return True
    return False


def _recordings(videos, aliases, season, *, owned, headings=(), wrapper='', year=None, uncertain=None):
    scoped = []
    head_seasons = set()
    foreign_heading = False
    for heading in headings:
        if _wrong_edition(heading, aliases, year):
            raise ValueError('来源分享的作品年份与登记不一致')
        elif heading == wrapper or _identity(heading, aliases) != 'other':
            head_seasons.update(_seasons(heading))
        else:
            foreign_heading = True
    if None in head_seasons or len(head_seasons) > 1 or (head_seasons and season and season not in head_seasons):
        raise ValueError('来源分享的季数不一致')
    season = season or next(iter(head_seasons), None)
    for row, folders, stem in videos:
        marker = _INDEX.search(stem) or _ENGLISH.search(stem)
        prefix = _identity(stem[:marker.start()], aliases) if marker else 'plain'
        inherited_wrapper = False
        if any(_wrong_edition(s, aliases, year) for s in [*folders, stem[:marker.start()] if marker else stem]):
            continue
        labels = [_identity(f, aliases) for f in folders]
        if folders and folders[0] == wrapper:
            labels[0] = 'work'
        # A selected share directory can use a transliterated or otherwise
        # obfuscated folder name while its files keep that same prefix.  The
        # selected wrapper is already the caller's concrete scope, so allow
        # the filename prefix to inherit the wrapper's work identity.  Keep
        # the foreign-heading guard below so a mixed share remains excluded.
        if (prefix == 'other' and wrapper and folders and folders[0] == wrapper
                and not foreign_heading):
            prefix = 'work'
            inherited_wrapper = True
        if 'other' in labels or (foreign_heading and prefix != 'work' and 'work' not in labels):
            continue
        seasons = set().union(*(_seasons(s) for s in [*folders, stem]))
        if prefix == 'other':
            # A release may use an unregistered translated title. Its existence
            # in this work's folder cannot certify coverage, but it can make a
            # write of this particular episode unsafe.
            if (uncertain is not None and re.fullmatch(r'[a-zA-Z0-9\s._()-]+', stem[:marker.start()])
                    and len(seasons) <= 1 and None not in seasons and not _PACK.search(_DATE.sub('', stem))):
                unit = marker.groupdict().get('unit', '集')
                n = _number(marker.groupdict().get('n') or marker[1])
                if n:
                    uncertain.add((next(iter(seasons), None), unit, n))
            continue
        scoped.append((row, folders, stem, seasons))
    observed_seasons = set().union(*(s for _, _, _, s in scoped))
    if season is None:
        if None in observed_seasons or len(observed_seasons) > 1:
            raise ValueError('多季来源缺少明确的登记季数')
        season = next(iter(observed_seasons), None)
        if season and any(not s for _, _, _, s in scoped):
            raise ValueError('视频所属季数不明确')
    records = []
    for row, folders, stem, seasons in scoped:
        if seasons and seasons != {season}:
            continue
        # A bare filename in a multi-season listing has no safe season.
        if not seasons and observed_seasons - {season} and not head_seasons:
            if owned:
                raise ValueError('本盘有未注明季数的正片')
            continue
        # `_instalment` intentionally rejects a foreign title prefix.  Once
        # the selected wrapper has established the work identity, parse from
        # the episode marker so a transliterated prefix cannot hide an
        # otherwise valid episode.
        parse_stem = stem[marker.start():] if inherited_wrapper and marker else stem
        item = _instalment(parse_stem, folders, season, aliases)
        if (_PACK.search(_DATE.sub('', stem)) or _CLAIM.search(stem) or _FULL.search(stem)
                or type(row.get('size')) is not int or row['size'] <= 0):
            item = None
        if item:
            unit, number, parts = item
            folder_indexes = [_INDEX.fullmatch(f) for f in folders]
            if any(m and (m['unit'], _number(m['n'])) != (unit, number) for m in folder_indexes):
                item = None
        if not item:
            if owned:
                raise ValueError('本盘已有视频的集期无法核对')
            continue
        records.append((row, unit, number, ''.join(p for p in '上中下' if p in parts)))
    return season, records


def _owned(resource, snapshot, root):
    if not isinstance(root, str) or not root.startswith('/'):
        raise ValueError('缺少作品目标目录')
    folder = _norm(_segments(root[1:])[-1])
    if not isinstance(resource, dict) or not _norm(resource.get('title')):
        raise ValueError('缺少登记片名')
    aliases = _aliases(resource, folder)
    if _wrong_edition(folder, aliases, resource.get('year')):
        raise ValueError('目标目录的作品年份与登记不一致')
    uncertain = set()
    registered = _registered_season(resource, folder)
    videos = _files(snapshot, root)
    siblings = {row['path'] for row, _, _ in videos}
    allow_first_season = registered is None and all(_seasons(_norm(path)) <= {1} for path in siblings)
    videos = [(row, folders, owned_stem(stem, row['name'], row['path'], siblings, allow_first_season))
              for row, folders, stem in videos]
    season, records = _recordings(videos, aliases, registered,
                                  owned=True, year=resource.get('year'), uncertain=uncertain)
    if len({unit for _, unit, _, _ in records}) > 1:
        raise ValueError('本盘混有集和期')
    return aliases, season, records, uncertain


def _explicit_full(entry, unit, parts):
    if unit != '期' or parts:
        return False
    stem = _norm(entry['name']).rsplit('.', 1)[0]
    number = _INDEX.search(stem)
    return bool(number and re.match(r'^[\s._(【\[-]*完整版(?:$|[\s._)】\]-]|4k|1080p|2160p)',
                                    stem[number.end():], re.I))


def owned_instalments(resource, owned_snapshot, root, *, full_editions=None, unresolved=None):
    """Individual observed identities, or None when coverage cannot be established."""
    try:
        _, season, records, uncertain = _owned(resource, owned_snapshot, root)
        if unresolved is not None:
            whole = {(unit, n) for _, unit, n, parts in records if not parts}
            unresolved.update((unit, n) for s, unit, n in uncertain if (not season or s in (None, season))
                              and (unit, n) not in whole)
    except ValueError:
        return None
    if full_editions is not None:
        full_editions.extend([season, unit, n, []] for unit, n in sorted({
            (unit, n) for entry, unit, n, parts in records if _explicit_full(entry, unit, parts)}))
    return [[season, unit, n, list(parts)] for unit, n, parts in sorted({r[1:] for r in records})]


def owned_file_coverage(resource, snapshot, root, *, wanted=(), required_full=()):
    """Map each precise instalment or part to the owned files that prove it."""
    try:
        _, season, records, _ = _owned(resource, snapshot, root)
    except ValueError:
        return {}
    requested = defaultdict(set)
    for s, u, n, p in wanted:
        requested[s, u, n].add(p)
    result = defaultdict(set)
    for entry, unit, number, parts in records:
        fid = entry.get('fid')
        if isinstance(fid, str) and fid:
            covered = set(parts or ('',))
            if _explicit_full(entry, unit, parts):
                covered.update(requested[season, unit, number])
            elif (season, unit, number, '') in required_full:
                covered.discard('')
            for part in covered:
                result[season, unit, number, part].add((entry['path'][len(root)+1:], entry['size'], fid))
    return result


def _source_context(source, videos, owned_records, aliases, *, trusted_registration_source=False):
    description = _norm(source.get('description'))
    headings = [_norm(h) for h in [source.get('title'), *(source.get('labels') or [])] if _norm(h)]
    headings = [h for h in headings if h != description]
    # Some providers use a single obfuscated outer folder. Recognise it only
    # from identical copies already present in the confirmed work directory.
    # Require two numbers or a distinctive dated/encoded recording. A matching
    # episode number, release group, or similar-looking title alone is insufficient.
    parents = {folders[0] if folders else '' for _, folders, _ in videos}
    wrapper = next(iter(parents)) if len(parents) == 1 else ''
    if (wrapper and wrapper in headings and re.search('[a-z]', wrapper, re.I)
            and (_may_be_share_alias(wrapper, aliases) or '丨' in wrapper)):
        # Keep a confirmed wrapper scoped to one work.  A second unrelated
        # heading indicates a mixed share and must disable the trusted fast
        # path as well as the conservative evidence path.
        if any(h != wrapper and _identity(h, aliases) == 'other' for h in headings):
            return headings, ''
        # A confirmed registration already ties this source URL to the work
        # and target directory.  Some providers rewrite the share wrapper on
        # every listing, so requiring an identical file in the target would
        # make a valid newly-added episode impossible to select.  Keep the
        # conservative same-file evidence for generic scans and relax it only
        # for that explicit registration path.
        if trusted_registration_source:
            return headings, wrapper
        known = {(row['name'], row['size']): (unit, n) for row, unit, n, _ in owned_records}
        matches = [(known[k], stem, row['size']) for row, _, stem in videos
                   if (k := (row['name'], row.get('size'))) in known]
        distinctive = any(_DATE.search(stem) or (
            _ENGLISH.search(stem) and len(set(_QUALITY.findall(stem))) >= 2) for _, stem, _ in matches)
        if distinctive or (len({number for number, _, _ in matches}) >= 2 and
                           len({size for _, _, size in matches}) >= 2):
            return headings, wrapper
    return headings, ''


def _number_filter(value):
    return type(value) is int and 1 <= value <= MAX_EPISODES


def select_missing_files(resource, source_snapshot, owned_snapshot, root, *,
                         start_episode=None, episodes=None, total=None, source_filter=None,
                         trusted_registration_source=False):
    """Return original source fields plus [season, unit, number, parts] for each missing leaf."""
    if ((start_episode is not None and not _number_filter(start_episode))
            or (total is not None and not _number_filter(total))):
        return []
    if episodes is not None:
        if not isinstance(episodes, (list, set, tuple, frozenset)) or not all(_number_filter(n) for n in episodes):
            return []
        episodes = set(episodes)
    try:
        aliases, season, stored, uncertain = _owned(resource, owned_snapshot, root)
        original = {}
        if release := numbered_release(resource, source_snapshot):
            source_snapshot, original = release
        videos = _files(source_snapshot)
        headings, wrapper = _source_context(
            source_snapshot, videos, stored, aliases,
            trusted_registration_source=trusted_registration_source,
        )
        source_season, candidates = _recordings(videos, aliases, season, owned=False, headings=headings,
                                                wrapper=wrapper, year=resource.get('year'))
    except (TypeError, ValueError):
        return []
    if season is None and source_season is not None and stored:
        # The source alone cannot assign a season to unlabelled owned files.
        return []
    units = {unit for _, unit, _, _ in stored}
    if not units:
        units = {unit for _, unit, _, _ in candidates}
    if len(units) != 1:
        return []
    saved = defaultdict(set)
    for _, unit, n, parts in stored:
        saved[n].update(parts or '*')
    for maybe_season, unit, n in uncertain:
        if unit in units and (not source_season or maybe_season in (None, source_season)):
            saved[n].add('*')
    groups = defaultdict(list)
    for row, unit, n, parts in candidates:
        row = original.get(row['path'], row)
        if (unit in units and n >= (start_episode or 1) and n <= (total or MAX_EPISODES)
                and (episodes is None or n in episodes) and (source_filter is None or source_filter(row))):
            groups[n].append((row, parts))
    chosen = []
    unit = next(iter(units))
    for n, versions in sorted(groups.items()):
        have = saved[n]
        # A bare copy blocks overlapping writes, even when it cannot prove any
        # particular part. In an empty target prefer a file explicitly marked
        # complete, then named parts, and finally one unsegmented edition.
        for row, parts in sorted(versions, key=lambda v: (not _explicit_full(v[0], unit, v[1]),
                                                         -len(v[1]), v[0]['path'])):
            if '*' in have or (not parts and have) or have.intersection(parts):
                continue
            chosen.append({**row, 'instalment': [source_season, unit, n, list(parts)]})
            have.update(parts or '*')
    return chosen
