"""Conservative single-episode recognition shared by coverage and save filters."""
import re
from collections import defaultdict

VIDEO = r'(?:mp4|mkv|avi|mov|ts|m4v|wmv|flv|webm|m2ts)'
MAX_EPISODES = 10000
EXTRAS = r'(?:预告|花絮|特辑|彩蛋|trailer|teaser|sample|extras|bonus|specials|幕后)'
TOKEN = r'(?:(?<![A-Za-z0-9])(?:S\d{1,3}E\d{1,5}|EP?\d{1,5})(?!\d)|第\d{1,5}集)'
RANGE = r'(?:E|第)\d{1,5}(?:集)?\s*[-~至到]\s*(?:E|第)?\d'
JOINED = r'(?:E\d{1,5})(?:E|EP)\d'


def episode_number(name, season):
    if not isinstance(name, str) or not re.search(r'\.' + VIDEO + r'$', name, re.I) or re.search(EXTRAS, name, re.I):
        return None
    stem = name.rsplit('.', 1)[0]
    seasons = [int(first or second) for first, second in re.findall(
        r'(?i)(?<![A-Za-z0-9])(?:Season[\s._-]*|S)(\d{1,3})(?!\d)|第(\d{1,3})季', stem)]
    if any(value != season for value in seasons):
        return None
    if re.search(RANGE + '|' + JOINED, stem, re.I):
        return None
    matches = list(re.finditer(TOKEN, stem, re.I))
    if not matches:
        return int(stem) if re.fullmatch(r'0*\d{1,4}', stem) and 0 < int(stem) <= MAX_EPISODES else None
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


def missing_pattern(saved, season):
    """Allow future single episodes too; do not freeze a filename allowlist."""
    blocked = '|'.join(str(n) for n in sorted(set(saved)) if 0 < n <= MAX_EPISODES)
    number = (r'(?!(?:0*(?:' + blocked + r'))(?!\d))' if blocked else '') + r'0*(?:[1-9]\d{0,3}|10000)(?!\d)'
    episode = (r'(?<![A-Za-z0-9])S0*' + str(season) + 'E' + number
               + r'|(?<![A-Za-z0-9])EP?' + number + r'|第' + number + '集')
    return (r'(?i)^(?!.*' + EXTRAS + r')(?!.*' + RANGE + r')(?!.*' + JOINED + r')(?!.*' + TOKEN + r'.*' + TOKEN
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


def source_pattern(entries, saved, season, total=None):
    """Poll-refreshed allowlist: one unambiguous flat filename per missing episode."""
    if any('/' in f['path'] or '\\' in f['path'] for f in entries):
        return None
    by_episode = defaultdict(list)
    for entry in entries:
        number = episode_number(entry['name'], season)
        if number is not None and number not in saved and (total is None or number <= total):
            by_episode[number].append(entry['name'])
    names = [names[0] for _, names in sorted(by_episode.items()) if len(names) == 1]
    if not names:
        return None
    pattern = r'^(?:' + '|'.join(re.escape(name) for name in names) + r')$'
    return pattern if len(pattern) <= 200000 else None
