"""Count identifiable main instalments inside one confirmed owned destination."""
import re
from collections import defaultdict

from .episodes import EPISODE_PACK, JOINED, VIDEO
from .matching import normalize_title
from .numbered_release import owned_stem
from .source_progress import (
    _CLAIM, _DATE, _EXTRA, _FULL, _INDEX, _NUMBER, _NUMBERED_PART, _PART, _parts, _QUALITY, _SEASON, _UNSAFE,
    _identity, _norm, _number, _video_index,
)


_VIDEO = re.compile(r'\.' + VIDEO + '$', re.I)
_ENGLISH = re.compile(r'(?<![a-z0-9])(?:s\d{1,3}e|ep?)(\d{1,5})(?!\d)', re.I)
_PACK = re.compile(rf'(?:合集|合辑|全集|合并版|连播|全季)|'
                   rf'{EPISODE_PACK}|{JOINED}|'
                   rf'(?:第|EP?)?{_NUMBER}\s*[集期]?\s*[-~～至到+＋&＆、–—]\s*(?:第|EP?)?{_NUMBER}(?:\s*[集期]|$)', re.I)
_SEPARATORS = re.compile(r'[\s._·()\[\]【】\-]*')
_QUALITY_TAIL = re.compile(rf'(?P<n>\d{{1,3}}?)[\s._-]*(?:{_QUALITY.pattern})'
                           rf'(?:[\s._-]*(?:{_QUALITY.pattern}))*[\s._-]*', re.I)


def _seasons(text):
    return {_number(a or b) for a, b in _SEASON.findall(text)}


def _aliases(resource, folder):
    titles = [_norm(resource.get(k)) for k in ('title', 'display_title', 'snapshot_title')]
    aliases = set()
    for title in [*titles, folder]:
        bare = re.sub(r'[\s(【[]*(?:19|20)\d{2}[\s)】\]]*$', '', title)
        for label in (title, bare):
            if normalized := normalize_title(label):
                aliases.add(normalized)
    return aliases


def _videos(snapshot, root, season=None):
    """Reject malformed listings, including rows that escaped the requested root."""
    if (not isinstance(snapshot, dict) or snapshot.get('complete') is not True
            or not isinstance(snapshot.get('files'), list) or not isinstance(root, str)
            or not root.startswith('/') or any(part in ('', '.', '..') or '\\' in part
                                                for part in root[1:].split('/'))):
        return None
    prefix = root + '/'
    videos = []
    siblings = {r['path'] for r in snapshot['files'] if isinstance(r, dict) and isinstance(r.get('path'), str)}
    allow_first_season = season is None and all(_seasons(_norm(path)) <= {1} for path in siblings)
    for row in snapshot['files']:
        if not isinstance(row, dict) or not isinstance(row.get('path'), str):
            return None
        path = row['path']
        relative = path[len(prefix):].split('/')
        if (not path.startswith(prefix) or relative[-1] != row.get('name') or
                any(p in ('', '.', '..') or '\\' in p or '\x00' in p for p in relative)):
            return None
        if _VIDEO.search(relative[-1]):
            size = row.get('size')
            segments = [_norm(part) for part in relative]
            if any(_EXTRA.search(segment) or _UNSAFE.search(segment) for segment in segments):
                continue
            stem = segments[-1].rsplit('.', 1)[0]
            stem = owned_stem(stem, row['name'], path, siblings, allow_first_season)
            if _PACK.search(_DATE.sub('', stem)) or _CLAIM.search(stem) or _FULL.search(stem):
                continue
            videos.append((segments[:-1], stem, type(size) is int and size > 0))
    return videos


def _instalment(stem, folders, season, aliases):
    """Return one number, its unit, and any explicitly named segment."""
    # The caller verified the owned destination, so bare numbers and E02 can
    # be used without a registered season when all other season data agrees.
    number = _video_index(stem, season or 1, True, aliases)
    marker = _INDEX.search(stem) or _ENGLISH.search(stem)
    if number:
        label = stem[marker.end():] if marker else ''
        if _NUMBERED_PART.search(label):
            return None
        return (*number, _parts(label))
    quality = _QUALITY_TAIL.fullmatch(stem)
    if quality and 0 < int(quality['n']) < 1000 and int(quality['n']) not in (360, 480, 720):
        return '集', int(quality['n']), set()
    # e.g. 第8期/下.mp4. A folder called 第8期 alone is insufficient.
    clean = _QUALITY.sub(' ', stem)
    if folders and (_PART.match(clean) or _QUALITY.fullmatch(stem)):
        folder = folders[-1]
        match = _INDEX.fullmatch(folder)
        if match and (n := _number(match['n'])):
            tail = _PART.sub('', clean, count=1)
            if _SEPARATORS.fullmatch(tail):
                return match['unit'], n, _parts(stem)
    return None


def extract_owned_progress(resource, snapshot, root):
    """Return verified per-directory counts; None retains the previous observation.

    Count each numbered instalment once, even with gaps, quality variants, or
    multiple parts. Report parts only for the latest number.
    """
    videos = _videos(snapshot, root, resource.get('season') if isinstance(resource, dict) else None)
    if videos is None or not isinstance(resource, dict):
        return None
    folder = _norm(root.rsplit('/', 1)[-1])
    aliases = _aliases(resource, folder)
    season = resource.get('season')
    if season is not None and (type(season) is not int or season < 1):
        return None
    root_seasons = _seasons(folder)
    if None in root_seasons or len(root_seasons) > 1 or (root_seasons and season and season not in root_seasons):
        return None
    season = season or next(iter(root_seasons), None)
    scoped = [(folders, stem, readable) for folders, stem, readable in videos
              if all(_identity(name, aliases) != 'other' for name in folders)]
    if not season:
        observed = {s for folders, stem, _ in scoped for item in [*folders, stem] for s in _seasons(item)}
        if len(observed) > 1 or None in observed:
            return None
        season = next(iter(observed), None)
        # If the season was inferred from a filename or subfolder, adjacent
        # unlabelled files have no season identity to support an exact count.
        if season and any(not any(_SEASON.search(x) for x in [*folders, stem]) for folders, stem, _ in scoped):
            return None
    numbers = defaultdict(dict)
    for folders, stem, readable in scoped:
        seasons = {s for item in [*folders, stem] for s in _seasons(item)}
        if seasons and seasons != {season}:
            continue
        marker = _INDEX.search(stem) or _ENGLISH.search(stem)
        if marker and _identity(stem[:marker.start()], aliases) == 'other':
            continue
        item = _instalment(stem, folders, season, aliases)
        if not item or not readable:
            return None
        unit, n, parts = item
        for folder_label in folders:
            match = _INDEX.fullmatch(folder_label)
            if match and (match['unit'], _number(match['n'])) != (unit, n):
                return None
        numbers[unit].setdefault(n, set()).update(parts)
    if len(numbers) > 1:
        return None
    if not numbers:
        if snapshot['files']:
            return None
        return dict(unit=None, saved_count=0, latest=None, parts=[], season=season)
    unit, numbers_by_index = next(iter(numbers.items()))
    latest = max(numbers_by_index)
    return dict(unit=unit, saved_count=len(numbers_by_index), latest=latest,
                parts=[p for p in '上中下' if p in numbers_by_index[latest]], season=season)

