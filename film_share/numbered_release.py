"""A narrowly structured, numbered TV release in one registered share."""
import re

from .matching import normalize_title
from .episodes import VIDEO


_REPAIR_ITEM = r'(?:音画同步|音轨|音频|画面|字幕)'
_REPAIR_SUFFIX = re.compile(r'[（(]修复' + _REPAIR_ITEM + r'(?:\s*[+＋、]\s*' + _REPAIR_ITEM + r')*[)）]$')


def without_repair_suffix(stem):
    """Remove a trailing technical repair note for numbered-file recognition only."""
    return _REPAIR_SUFFIX.sub('', stem)


def numbered_release(resource, snapshot):
    """Return a parsing view and its original entries; provider IDs/paths stay untouched."""
    if not isinstance(snapshot, dict) or snapshot.get('complete') is not True:
        return None
    rows = snapshot.get('files')
    if not isinstance(rows, list) or not rows or not isinstance(resource.get('title'), str):
        return None
    parsed, originals = [], {}
    numbers, wrappers, seen = set(), set(), set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        name = row.get('name')
        relative = row.get('path')
        if not isinstance(name, str) or not isinstance(relative, str) or relative in seen:
            return None
        path = relative.split('/')
        if (path[-1] != name or any(part in ('', '.', '..') for part in path)
                or '\\' in relative or any(ord(c) < 32 for c in relative)):
            return None
        seen.add(relative)
        if not re.search(r'\.' + VIDEO + '$', name, re.I):
            continue
        if len(path) not in (2, 3) or path[-1] != name or not path[0] or type(row.get('size')) != int or row['size'] <= 0:
            return None
        stem, dot, ext = name.rpartition('.')
        match = re.fullmatch(r'(?:第(\d{1,3})集|(?:S01E)?(\d{1,3}))(?:[. _-]*(?:4K|1080P|2160P|高码率))*[. ]*\.(\w+)',
                             without_repair_suffix(stem) + dot + ext, re.I)
        if not match:
            return None
        n = int(match[1] or match[2])
        if not 1 <= n < 360 or (name.upper().startswith('S01E') and resource.get('season') not in (None, 1)):
            return None
        if len(path) == 3:
            span = re.fullmatch(r'【(\d{1,3})-(\d{1,3})】(?:4K|1080P|2160P)?', path[1], re.I)
            if not span or not int(span[1]) <= n <= int(span[2]):
                return None
        wrappers.add(path[0])
        numbers.add(n)
        label = f'第{n}集.版本{len(parsed)+1}.{match[3]}'
        virtual = f'{resource["title"]}/{label}'
        originals[virtual] = row
        parsed.append({**row, 'name': label, 'path': virtual})
    if len(wrappers) != 1 or not numbers:
        return None
    wrapper, = wrappers
    exact = normalize_title(wrapper) == normalize_title(resource['title'])
    decorated = re.fullmatch(r'(?:【[A-Za-z]】[^\w/【】]*){2,6}(\d{1,3})', wrapper)
    headings = [s for s in [snapshot.get('title'), *(snapshot.get('labels') or [])] if s]
    if not exact:
        # A share's folder label can lag behind files added to the same release.
        if (not decorated or len(numbers) < 2 or not 1 <= int(decorated[1]) <= max(numbers)
                or wrapper not in headings or numbers != set(range(1, max(numbers)+1))
                or resource.get('season') not in (None, 1)
                or any(not isinstance(s, str) or re.sub(r'\d+$', '', s) != wrapper[:decorated.start(1)]
                       for s in headings)):
            return None
    elif any(not isinstance(s, str) or normalize_title(s) != normalize_title(wrapper) for s in headings):
        return None
    return {**snapshot, 'title': resource['title'], 'labels': [resource['title']], 'files': parsed}, originals


def owned_stem(stem, name, path, siblings, allow_first_season):
    """Recognise a provider's numbered copy only alongside its original file."""
    duplicate = re.fullmatch(r'(.+)\(\d+\)(\.\w+)', name)
    if duplicate and path[:-len(name)] + duplicate[1] + duplicate[2] in siblings:
        stem = re.sub(r'\(\d+\)$', '', stem)
    if allow_first_season and re.fullmatch(r's01e\d{1,3}(?:[. _-]*(?:4k|1080p|2160p|高码率))*', stem, re.I):
        return stem[4:]
    return stem
