"""Derive registration progress from a complete, read-only share listing."""
import re
import unicodedata

from .episodes import EXTRAS, MAX_EPISODES, VIDEO, episode_number
from .matching import normalize_title
from .numbered_release import numbered_release, without_repair_suffix


_NUMBER = r'(?:[0-9]{1,5}|[零〇一二两三四五六七八九十百千]{1,9})'
_UNIT = r'(?P<unit>[集期])'
_N = rf'(?P<n>{_NUMBER})'
_INDEX = re.compile(rf'第\s*{_N}\s*{_UNIT}')
_PART = re.compile(r'^[\s._·:,，、+&和及()\[\]【】《》-]*([上中下](?:[\s、+和及&]*[中下]){0,2})'
                   r'(?:半[集期场段篇部]?|[集期篇部场段])?(?=$|[\s._·:,，、+&和及!！?？()\[\]【】《》-])')
_NUMBERED_PART = re.compile(r'(?<![a-z])(?:part|pt|cd|disc)[ ._-]*\d+|第[0-9一二三四五六七八九十]+(?:部分|段)', re.I)
_CLAIM = re.compile(rf'(?P<kind>更新(?:至|到)|更至|已更新(?:至|到)?|总计|总共|共|全)\s*第?\s*{_N}\s*{_UNIT}')
_FULL = re.compile(rf'(?<![\d零〇一二两三四五六七八九十百千]){_N}\s*{_UNIT}\s*全(?!部|集|季|\s*{_NUMBER})')
_NEGATIVE = re.compile(r'(?:预计|预定|计划|即将|拟|尚未|还未|尚没|没有|未能|无法|并非|不是|非|未|待)\s*$')
_SEASON = re.compile(rf'(?:第({_NUMBER})季|(?<![a-z0-9])(?:season[\s._-]*|s)(\d{{1,3}})(?!\d))', re.I)
_EXTRA = re.compile(EXTRAS + r'|抢[鲜鮮]版|沉浸版|番外|纯享|加更|超前(?:看|版|点映)?|先导|抢先看|片花|片段|精华|精编|解说|衍生|reaction|(?<![a-z])(?:sp|ova)(?=[._\s\d-]|$)', re.I)
_QUALITY = re.compile(r'(?:[248]k|(?:2160|1080|720|480)p|(?:24|25|30|50|60|120)fps|'
                      r'h[.]?26[45]|x26[45]|hevc|aac|10bit|web[\s._-]*dl|hdr(?:10\+?)?|'
                      r'高码[率卒]|超高清|超清|高清|蓝光|正片|中字|中文字幕|国语|双语|杜比)', re.I)
_SEP = r'[\s._\[\]()【】《》·\-]+'
_DATE = re.compile(r'(?<!\d)(?:19|20)\d{2}(?:[ ._年-](?:1[0-2]|0?[1-9])[ ._月-](?:3[01]|[12]\d|0?[1-9])日?'
                   r'|(?:1[0-2]|0[1-9])(?:3[01]|[12]\d|0[1-9]))(?!\d)')
_NEUTRAL = re.compile(r'(?:剧集|视频|合集|全集|连载中|更新中|已完结|完结|正片|百度网盘|夸克网盘|'
                      r'分享(?:的文件)?|我的分享|上集|下集|上篇|下篇|上|中|下|版|(?:19|20)\d{2}年?)', re.I)
_LANG = str.maketrans('總數兩萬連載說預純華國語碼發齊畫質週', '总数两万连载说预纯华国语码发齐画质周')
_UNSAFE = re.compile(r'https?://|www\.|提取码|密码|口令|[微薇]信|公众号|二维码|扫码|加群|进群|推广|广告|关注|telegram|t\.me/', re.I)
_NOTE = re.compile(r'每(?:周|星期)[一二三四五六七日天、至到和及-]{1,12}\s*(?:晚(?:上)?|早(?:上)?|上午|下午|中午|凌晨)?'
                   r'(?:\d{1,2}(?:[:：]\d{2}|点(?:半|\d{1,2}分)?))?\s*(?:更新|播出|上线)'
                   rf'(?:\s*{_NUMBER}\s*[集期])?|连载中|更新中|尚未完结|未完结|已完结|'
                   r'中文字幕|简繁字幕|中英双语字幕|简体字幕|繁体字幕|中英字幕|国语配音|'
                   r'(?<![a-z0-9])(?:[248]k|(?:1080|2160|720)p|杜比视界|HDR10\+?)(?![a-z0-9])', re.I)
_DIGITS = dict(zip('零一二三四五六七八九', range(10)), 〇=0, 两=2)


def _norm(s):
    return unicodedata.normalize('NFKC', s).translate(_LANG).strip() if isinstance(s, str) else ''


def _parts(label):
    clean = _QUALITY.sub(' ', _DATE.sub(' ', label))
    found = set()
    for text in (clean, *re.findall(r'[（(\[【]([^()（）\[\]【】]+)[）)\]】]', clean)):
        while match := _PART.match(text):
            found.update(set(match[1]).intersection('上中下'))
            text = text[match.end():]
    return found


def publication_state(text):
    """Accept an explicit release status, excluding predictions and conflicting statements."""
    states = set()
    for clause in re.split(r'[,，;；。!?！？\n\r]', _norm(text)):
        if not clause or _EXTRA.search(clause) or _UNSAFE.search(clause):
            continue
        if re.search(r'尚未完结|未完结|连载中|更新中|正在连载', clause):
            states.add('ongoing')
        elif (not re.search(r'预计|计划|即将|将于|待|下周|可能|何时|是否|并非|不是|尚未|还没|没有|未播|未能|不确定', clause)
              and re.search(r'已完结|已播完|播出完毕|全部播完|(?<!未)完结(?=$|[\s)】）])', clause)):
            states.add('completed')
    return next(iter(states)) if len(states) == 1 else 'unknown'


def _number(text):
    if text.isascii() and text.isdigit():
        n = int(text)
    elif text and all(c in _DIGITS for c in text):
        n = int(''.join(str(_DIGITS[c]) for c in text))
    else:
        n = 0
        part = None
        previous = 10000
        for char in text:
            if char in _DIGITS:
                if part not in (None, 0):
                    return None
                part = _DIGITS[char]
            else:
                place = {'千': 1000, '百': 100, '十': 10}.get(char, 0)
                if not 0 < place < previous or (part is None and (n or place != 10)):
                    return None
                n += (1 if part is None else part) * place
                previous, part = place, None
        n += part or 0
    return n if 0 < n <= MAX_EPISODES else None


def _season_ok(text, season):
    numbers = {_number(a or b) for a, b in _SEASON.findall(text)}
    return not numbers or (season is not None and numbers == {season})


def _neutral(text):
    for pattern in (_CLAIM, _FULL, _INDEX, _SEASON, _DATE, _NOTE, _QUALITY, _NEUTRAL):
        text = pattern.sub(' ', text)
    return not normalize_title(text)


def _identity(text, aliases):
    """Classify a heading or filename prefix without fuzzy title matching."""
    compact = normalize_title(text)
    for alias in aliases:
        before, found, after = compact.partition(alias)
        if (found and (_neutral(before) or re.fullmatch('[a-z]', before))
                and (_neutral(after) or _CLAIM.match(after) or _INDEX.match(after))):
            return 'work'
    return 'plain' if _neutral(text) else 'other'


def _may_be_share_alias(folder, aliases):
    if _identity(folder, aliases) in ('work', 'plain'):
        return True
    name = normalize_title(_SEASON.sub('', folder))
    if re.fullmatch(r'[a-z0-9]+', name):
        return True
    # An exact confirmed share is the identity anchor. Only tolerate an
    # obfuscated wrapper here, never explicitly different works or sequels.
    letters = {c for c in name if '\u3400' <= c <= '\u9fff'}
    return (not any(a in name for a in aliases)
            and any(len(letters.intersection(a)) >= 2 for a in aliases))


def _claims(text):
    for pattern in (_CLAIM, _FULL):
        for m in pattern.finditer(text):
            if _NEGATIVE.search(text[max(0, m.start()-12):m.start()]):
                continue
            value = _number(m['n'])
            if value is not None:
                kind = m.groupdict().get('kind') or '全'
                yield ('latest' if '更' in kind else 'total', m['unit'], value)


def _source_note(description, aliases):
    if not description or _UNSAFE.search(description):
        return None
    notes = []
    for clause in re.split(r'[,，;；。\n\r]', description):
        if _EXTRA.search(clause):
            continue
        # Only short, recognisable update notes belong in the registration.
        if _identity(clause, aliases) not in ('work', 'plain'):
            continue
        for m in _NOTE.finditer(clause):
            if not _NEGATIVE.search(clause[:m.start()]):
                value = m[0].strip()
                if value not in notes:
                    notes.append(value)
    return '，'.join(notes) or None


def _video_index(stem, season, anchored, aliases):
    # Promotional versions and package ranges cannot establish one instalment.
    if _EXTRA.search(stem) or not _season_ok(stem, season):
        return None
    if re.search(rf'(?:第|EP?)?{_NUMBER}\s*[集期]?\s*[-~～至到+＋&＆、–—]\s*(?:第|EP?)?{_NUMBER}\s*[集期]',
                 _DATE.sub('', stem), re.I):
        return None
    positions = list(_INDEX.finditer(stem))
    if positions:
        if len(positions) != 1 or _CLAIM.search(stem) or _FULL.search(stem):
            return None
        match = positions[0]
        prefix = stem[:match.start()]
        if _identity(prefix, aliases) == 'other':
            return None
        number = _number(match['n'])
        return (match['unit'], number) if number is not None else None

    token = re.search(r'(?<![a-z0-9])(?:S\d{1,3}E|EP?)(\d{1,5})(?!\d)', stem, re.I)
    if token:
        scope = _identity(stem[:token.start()], aliases)
        if season and (scope == 'work' or (anchored and scope == 'plain')):
            n = episode_number(stem + '.mp4', season)
            return ('集', n) if n is not None else None
        return None
    # The complete remainder of a bare number must be recognised quality tags.
    # This excludes release dates, "01-02" packs and unrelated show names.
    numeric = re.fullmatch(r'(\d{1,3})(.*)', stem)
    if season and anchored and numeric:
        tail = _QUALITY.sub('', without_repair_suffix(numeric[2]))
        n = int(numeric[1])
        if n > 0 and n not in (360, 480, 720) and (not tail or re.fullmatch(_SEP, tail)):
            return '集', n
    return None


def extract_source_progress(resource, snapshot, *, trusted_registration_source=False):
    """Return independently supported fields; None means preserve the saved value."""
    empty = dict(latest_episode=None, total_episodes=None, unit=None, description=None)
    if (not isinstance(snapshot, dict) or snapshot.get('state') != 'available'
            or snapshot.get('complete') is not True):
        return empty
    if trusted_registration_source and (release := numbered_release(resource, snapshot)):
        snapshot = release[0]
    titles = [_norm(resource.get(k)) for k in ('title', 'display_title', 'snapshot_title')]
    aliases = {normalize_title(s) for s in titles if s}
    for title in titles:
        base = re.sub(r'[\s(【[]*(?:19|20)\d{2}[\s)】\]]*$', '', title)
        if len(normalize_title(base)) >= 2:
            aliases.add(normalize_title(base))
    if not aliases:
        return empty
    season = resource.get('season')
    labels = [_norm(t) for t in snapshot.get('labels', []) if isinstance(t, str)]
    title, description = _norm(snapshot.get('title')), _norm(snapshot.get('description'))
    headings = [t for t in (title, *labels) if t and t != description]
    files = snapshot.get('files') or []
    root = ''
    if trusted_registration_source:
        first_parts = {path.partition('/')[0] if '/' in path else '' for f in files if isinstance(f, dict)
                       and re.search(r'\.' + VIDEO + '$', _norm(f.get('name')), re.I)
                       and (path := _norm(f.get('path')))}
        if len(first_parts) == 1:
            first = next(iter(first_parts))
            if (first and first in headings and _may_be_share_alias(first, aliases)
                    and not _EXTRA.search(first) and not _UNSAFE.search(first)):
                # One outer folder of a user-confirmed share may be in pinyin
                # or have anti-search spelling. Retain all inner boundaries.
                root = first
    heading_seasons = {_number(a or b) for text in headings if text == root or _identity(text, aliases) == 'work'
                       for a, b in _SEASON.findall(text)}
    if len(heading_seasons) > 1 or (season is not None and heading_seasons and heading_seasons != {season}):
        return empty
    if season is None and len(heading_seasons) == 1:
        season = next(iter(heading_seasons))
    filter_to_scoped_season = False
    if season is None:
        seasons = {_number(a or b) for row in files if isinstance(row, dict)
                   and re.search(r'\.' + VIDEO + '$', _norm(row.get('name')), re.I)
                   and not _EXTRA.search(path := _norm(row.get('path')))
                   for a, b in _SEASON.findall(path)}
        if len(seasons) > 1:
            return empty
        if seasons:
            season = next(iter(seasons))
            filter_to_scoped_season = True
    anchored = bool(root) or any(_identity(t, aliases) == 'work' and _season_ok(t, season) for t in headings)
    other_root = any(t != root and (_identity(t, aliases) == 'other' or not _season_ok(t, season)
                                    or _EXTRA.search(t) or _UNSAFE.search(t)) for t in headings)
    latest, totals, observed = set(), set(), set()
    readable = set()
    segments = {}
    states = set()
    note = _source_note(description, aliases) if anchored or not other_root else None
    if note:
        empty['note'] = note

    def collect(text):
        if _season_ok(text, season) and not _EXTRA.search(text) and not _UNSAFE.search(text):
            if trusted_registration_source and (state := publication_state(text)) != 'unknown':
                states.add(state)
            for kind, unit, n in _claims(text):
                (latest if kind == 'latest' else totals).add((unit, n))

    for heading in headings:
        identity = _identity(heading, aliases)
        if heading == root or identity == 'work' or (identity == 'plain' and not other_root):
            collect(heading)
    if description and not _UNSAFE.search(description) and (anchored or not other_root):
        # Explicit progress clauses from the share description are useful;
        # scope titles embedded in each clause and discard unrelated prose.
        for clause in re.split(r'[,，;；。\n\r]', description):
            if _identity(clause, aliases) in ('work', 'plain'):
                collect(clause)
            first = _CLAIM.search(clause) or _FULL.search(clause)
            if first and _identity(clause[:first.start()], aliases) != 'other':
                collect(clause)

    for entry in files:
        if not isinstance(entry, dict) or entry.get('size') == 0:
            continue
        name = _norm(entry.get('name'))
        path = _norm(entry.get('path', name))
        parts = path.split('/')
        if (not re.search(r'\.' + VIDEO + '$', name, re.I) or parts[-1] != name
                or any(p in ('', '.', '..') or '\\' in p for p in parts)):
            continue
        scope = anchored and not other_root
        for i, folder in enumerate(parts[:-1]):
            if i == 0 and folder == root:
                scope = True
                continue
            identity = _identity(folder, aliases)
            if identity == 'other' or _EXTRA.search(folder) or not _season_ok(folder, season):
                break
            scope |= identity == 'work'
            if scope or not other_root:
                collect(folder)
        else:
            stem = name.rsplit('.', 1)[0]
            if filter_to_scoped_season and not _SEASON.search(path):
                continue
            if other_root and not scope:
                first = _INDEX.search(stem)
                if not first or _identity(stem[:first.start()], aliases) != 'work':
                    continue
            index = _video_index(stem, season, scope, aliases)
            folder_number = _INDEX.fullmatch(parts[-2]) if len(parts) >= 2 else None
            part_label = ''
            if index and (marker := _INDEX.search(stem)):
                part_label = stem[marker.end():]
            elif (not index and trusted_registration_source and folder_number and scope and _PART.match(stem)
                  and _neutral(_PART.sub('', stem, count=1)) and (n := _number(folder_number['n']))):
                index, part_label = (folder_number['unit'], n), stem
            if index:
                observed.add(index)
                if trusted_registration_source and type(entry.get('size')) is int and entry['size'] > 0:
                    readable.add(index)
                    if recorded_parts := _parts(part_label):
                        segments.setdefault(index, set()).update(recorded_parts)

    proof = {}
    if trusted_registration_source and states:
        proof['series_status'] = next(iter(states)) if len(states) == 1 else 'unknown'
        empty.update(proof)

    units = {u for u, _ in latest | totals | observed}
    if len(units) != 1:
        return empty
    unit = next(iter(units))
    if readable:
        proof['last_file'] = max(n for u, n in readable if u == unit)
    if segments:
        proof['segmented'] = {str(n): ''.join(p for p in '上中下' if p in parts)
                              for (u, n), parts in segments.items() if u == unit}
    claim = next(iter(latest))[1] if len(latest) == 1 else None
    total = next(iter(totals))[1] if len(totals) == 1 else None
    highest = max((n for _, n in observed), default=claim)
    if total and highest and total < highest:
        if not observed:
            return empty
        total = None
    phrases = []
    if claim is not None and claim == highest:
        phrases.append(f'更新至第{claim}{unit}')
    if total is not None:
        phrases.append(f'共{total}{unit}')
    return dict(latest_episode=highest, total_episodes=total, unit=unit if highest or total else None,
                description='，'.join(phrases) or None, **proof, **({'note': note} if note else {}),
                **({'season': season} if trusted_registration_source and season is not None else {}))
