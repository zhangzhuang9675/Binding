"""Conservative single-episode recognition shared by coverage and save filters."""
import re
from collections import defaultdict

VIDEO = r'(?:mp4|mkv|avi|mov|ts|m4v|wmv|flv|webm|m2ts)'
MAX_EPISODES = 10000
EXTRAS = r'(?:预告|花絮|特辑|彩蛋|trailer|teaser|sample|extras|bonus|specials|幕后)'
TOKEN = r'(?:(?<![A-Za-z0-9])(?:S\d{1,3}E\d{1,5}|EP?\d{1,5})(?!\d)|第\d{1,5}集)'
RANGE = r'(?:E|第)\d{1,5}(?:集)?\s*[-~至到]\s*(?:E|第)?\d'
JOINED = r'(?:E\d{1,5})(?:E|EP)\d'
SEASON_PREFIX = r'(?<![A-Za-z0-9])(?:Season[\s._-]*|S)'
EPISODE_PACK = (r'(?:EP?|第)\d{1,5}(?:集)?\s*(?:EP?\d|'
                r'[-~～至到+＋&＆、–—]\s*(?:(?:EP?|第)\d|\d{1,5}(?![A-Za-z0-9])))')


def episode_number(name, season):
    if not isinstance(name, str) or not re.search(r'\.' + VIDEO + r'$', name, re.I) or re.search(EXTRAS, name, re.I):
        return None
    stem = name.rsplit('.', 1)[0]
    seasons = [int(first or second) for first, second in re.findall(
        SEASON_PREFIX + r'(\d{1,3})(?!\d)|第(\d{1,3})季', stem, re.I)]
    if any(value != season for value in seasons):
        return None
    if re.search(RANGE + '|' + JOINED + '|' + EPISODE_PACK, stem, re.I):
        return None
    matches = list(re.finditer(TOKEN, stem, re.I))
    if not matches:
        return int(stem) if re.fullmatch(r'0*\d{1,5}', stem) and 0 < int(stem) <= MAX_EPISODES else None
    if len(matches) != 1:
        return None
    token = matches[0].group()
    numbered = re.fullmatch(r'S(\d+)E(\d+)', token, re.I)
    if numbered:
        if int(numbered[1]) != season:
            return None
        number = int(numbered[2])
    else:
        number = int(re.search(r'\d+', token)[0])
    return number if 0 < number <= MAX_EPISODES else None


def start_episode_marker(start_episode):
    if start_episode is None:
        return ''
    if type(start_episode) is not int or not 1 <= start_episode <= MAX_EPISODES:
        raise ValueError(f'起始集数须为 1 至 {MAX_EPISODES} 的整数')
    return f'(?#start_episode={start_episode})'


def pattern_start_episode(pattern):
    if not isinstance(pattern, str):
        return None
    match = re.match(r'(?:\(\?i\))?\(\?#start_episode=([1-9][0-9]{0,4})\)', pattern)
    if match and int(match[1]) <= MAX_EPISODES:
        return int(match[1])
    return None


def _episode_number_range(first):
    """Compact inclusive interval from first through 10000, without leading zeroes."""
    if first == MAX_EPISODES:
        return str(MAX_EPISODES)
    digits = str(first)
    choices = [digits, str(MAX_EPISODES)]
    # Same width: the first differing digit must be greater, then any suffix.
    for index, digit in enumerate(digits):
        if digit != '9':
            remaining = len(digits) - index - 1
            suffix = rf'\d{{{remaining}}}' if remaining else ''
            choices.append(digits[:index] + f'[{int(digit) + 1}-9]' + suffix)
    # Every longer integer up through 9999 also qualifies.
    if len(digits) < 4:
        choices.append(rf'[1-9]\d{{{len(digits)},3}}')
    return '(?:' + '|'.join(choices) + ')'


def missing_pattern(saved, season, start_episode=None):
    """Allow future single episodes too; do not freeze a filename allowlist."""
    marker = start_episode_marker(start_episode)
    minimum = start_episode or 1
    blocked = '|'.join(str(n) for n in sorted(set(saved)) if minimum <= n <= MAX_EPISODES)
    allowed = _episode_number_range(minimum) if minimum > 1 else r'(?:[1-9]\d{0,3}|10000)'
    number = (r'(?!(?:0*(?:' + blocked + r'))(?!\d))' if blocked else '') + '0*' + allowed + r'(?!\d)'
    episode = (r'(?<![A-Za-z0-9])S0*' + str(season) + 'E' + number
               + r'|(?<![A-Za-z0-9])EP?' + number + r'|第' + number + '集')
    scoped = ''
    if start_episode is not None:
        other_season = rf'(?!0*{season}(?!\d))\d{{1,3}}(?!\d)'
        scoped = rf'(?!.*(?:{SEASON_PREFIX}{other_season}|第{other_season}季))(?!.*{EPISODE_PACK})'
    return (r'(?i)' + marker + '^' + scoped + r'(?!.*' + EXTRAS + r')(?!.*' + RANGE + r')(?!.*' + JOINED + r')(?!.*' + TOKEN + r'.*' + TOKEN
            + r')(?:.*(?:' + episode + r').*|' + number + r')\.' + VIDEO + r'$')


def file_episode(entry, season, root):
    """Coverage is scoped to the selected directory and season, including parents."""
    path = entry.get('path', '')
    prefix = root.rstrip('/') + '/'
    if not path.startswith(prefix):
        return None
    relative = path[len(prefix):]
    parts = relative.split('/')
    if not parts or parts[-1] != entry.get('name') or any(part in ('', '.', '..') for part in parts):
        return None
    for parent in parts[:-1]:
        # Nested files require an explicit matching season folder. Unknown
        # category/bonus folders cannot prove this season's completeness.
        match = re.fullmatch(r'(?:S|Season\s*|第)(\d+)(?:季)?', parent, re.I)
        if not match or int(match[1]) != season:
            return None
    return episode_number(entry['name'], season)


def source_pattern(entries, saved, season, total=None, start_episode=None):
    """Poll-refreshed allowlist: one unambiguous flat filename per missing episode."""
    if any('/' in f['path'] or '\\' in f['path'] for f in entries):
        return None
    marker = start_episode_marker(start_episode)
    by_episode = defaultdict(list)
    for entry in entries:
        number = episode_number(entry['name'], season)
        if number is not None and number >= (start_episode or 1) and number not in saved and (total is None or number <= total):
            by_episode[number].append(entry['name'])
    names = [names[0] for _, names in sorted(by_episode.items()) if len(names) == 1]
    if not names:
        return None
    pattern = marker + r'^(?:' + '|'.join(re.escape(name) for name in names) + r')$'
    return pattern if len(pattern) <= 200000 else None
