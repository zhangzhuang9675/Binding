"""Publication status and verified coverage of the registered destination drives."""
from collections import defaultdict

from .episodes import MAX_EPISODES
from .registration_coverage import covered_item
from .source_progress import _claims, _norm, publication_state
from .transfer_links import TransferLinks


DRIVES = ('baidu', 'quark')
NAMES = {'baidu': '百度', 'quark': '夸克'}


def registration_drives(resource):
    # Unreachable destinations remain required. A temporarily absent account
    # or task must never turn a two-drive registration into a one-drive one.
    return tuple(d for d in DRIVES if TransferLinks._resource_urls(resource, d))


def _total(resource, source):
    corrections = resource.get('corrections') or {}
    declared = {(n, unit) for kind, unit, n in _claims(_norm(resource.get('description'))) if kind == 'total'}
    if corrections.get('total_episodes') is not None:
        units = {unit for _, unit in declared}
        return corrections['total_episodes'], source.get('total_unit') or (next(iter(units)) if len(units) == 1 else None)
    if source.get('conflicting_totals') or source.get('conflicting_units'):
        return None, None
    if source.get('total_episodes') is not None:
        return source['total_episodes'], source.get('total_unit')
    if len(declared) == 1:
        return next(iter(declared))
    return None, None


def source_completion_transition(resource, previous, current, claims, started, all_read):
    """Date a newly observed finale once. Repeated scans cannot overrule a later admin edit."""
    if previous.get('season') and current.get('season') and previous['season'] != current['season']:
        previous = {}
    reference = previous.get('release_reference')
    if reference is None and any(key in previous for key in ('latest', 'last_file', 'series_status', 'source_note', 'total')):
        old_state = previous.get('series_status') or publication_state(previous.get('source_note'))
        reference = {'file': previous.get('last_file'), 'ended': old_state == 'completed'}
    if reference is not None:
        current['release_reference'] = reference
    if not all_read or not claims or any(current.get(key) for key in
            ('conflicting_totals', 'conflicting_seasons', 'conflicting_units')):
        return
    states = {c['series_status'] for c in claims if c.get('series_status')}
    old_file = (reference or {}).get('file')
    comparison = old_file or previous.get('latest')
    explicit_change = reference is not None and states == {'completed'} and not reference['ended']

    claimed_total = current.get('total')
    total, unit = _total(resource, {'total_episodes': claimed_total[0], 'total_unit': claimed_total[1]}
                         if claimed_total else {})
    reached_final = (type(total) is int and unit in ('集', None) and comparison is not None
                     and comparison[1] == '集' and comparison[0] < total
                     and current.get('latest') == [total, '集']
                     and any(c.get('unit') == '集' and c.get('last_file') == total for c in claims))
    newest = current.get('last_file')
    if old_file and newest and old_file[1] == newest[1] and newest[0] < old_file[0]:
        newest = old_file
    if states or newest or reference is not None:
        current['release_reference'] = {'file': newest or old_file, 'ended': (
            states == {'completed'} if states else bool(reference and reference['ended']))}
    if states and states != {'completed'}:
        current.pop('completion_transition', None)
        return
    if reached_final and not states and current.get('series_status') == 'ongoing':
        # An earlier share label described it as airing. The latest complete
        # scan now supplies the finale without a contradictory release status.
        current.pop('series_status')
    if explicit_change or reached_final:
        current['completion_transition'] = started


def registration_lifecycle(resource, source, inventories):
    total, unit = _total(resource, source)
    last_file = source.get('last_file')
    manual = (resource.get('corrections') or {}).get('series_status')
    automatic = source.get('series_status') or publication_state(resource.get('description'))
    if 'series_status' not in source and unit in ('集', None) and type(total) is int and last_file == [total, '集']:
        automatic = 'completed'
    status = manual or automatic
    if manual == 'ongoing' and automatic == 'completed' and source.get('new_completion'):
        status = 'completed'
    result = {'status': status, 'ready_to_delete': False, 'message': ''}
    if status != 'completed':
        return result
    if source.get('conflicting_seasons') or source.get('conflicting_units'):
        return {**result, 'message': '来源的季数或集期类型不一致，请核对。'}
    if type(total) is not int or not 1 <= total <= MAX_EPISODES:
        return {**result, 'message': '请核实本季总集数或总期数。'}
    if (source.get('latest_episode') or 0) > total or (last_file and last_file[0] > total):
        return {**result, 'message': '来源编号超过登记总数，请核实本季总数。'}
    drives = registration_drives(resource)
    if not drives:
        return {**result, 'message': '请核对本作品的网盘来源。'}
    missing_drives = [NAMES[d] for d in drives if d not in inventories]
    if missing_drives:
        return {**result, 'message': '等待核对' + '、'.join(missing_drives) + '保存目录。'}
    parts_by_drive = {}
    observations = {}
    seasons = {s for s in (resource.get('season'), source.get('season')) if s is not None}
    units = {unit} if unit else set()
    for drive in drives:
        by_number = defaultdict(set)
        for season, label, number, parts in inventories[drive]['instalments']:
            seasons.add(season)
            units.add(label)
            if number > total:
                return {**result, 'message': '网盘编号超过登记总数，请核实本季总数。'}
            by_number[number].update(parts or [''])
        parts_by_drive[drive] = by_number
        observations[drive] = {
            'items': {(s, u, n, p) for s, u, n, parts in inventories[drive]['instalments'] for p in parts or ('',)},
            'full': {(s, u, n, '') for s, u, n, _ in inventories[drive].get('full', [])},
        }
    if len(seasons) > 1 or len(units) > 1:
        return {**result, 'message': '来源与网盘的季数或集期类型不一致，请核对。'}
    unit = next(iter(units), '集/期')
    season = next(iter(seasons), None)
    source_parts = source.get('segmented') or {}
    missing = {d: [] for d in drives}
    uncertain = []
    for number in range(1, total + 1):
        expected = set(source_parts.get(str(number), ''))
        for saved in parts_by_drive.values():
            expected.update(saved.get(number, set()) - {''})
        # A visibly split issue is incomplete with only an upper or lower
        # segment. Include the middle segment when any source or drive names it.
        if expected:
            expected.update('上下')
        for drive in drives:
            actual = parts_by_drive[drive].get(number, set())
            absent = ''.join(p for p in '上中下' if p in expected and
                             not covered_item((season, unit, number, p), observations[drive]))
            if absent and '' in actual:
                uncertain.append(f'{NAMES[drive]}第{number}{unit}有未标分段的文件，请核对{absent}。')
                continue
            if not actual or absent:
                missing[drive].append(f'第{number}{unit}' + (absent if actual else ''))
    summaries = uncertain
    for drive, gaps in missing.items():
        if gaps:
            text = '、'.join(gaps[:3]) + (f'等{len(gaps)}个缺项' if len(gaps) > 3 else '')
            summaries.append(f'{NAMES[drive]}缺{text}')
    if summaries:
        return {**result, 'message': '；'.join(summaries)}
    return {**result, 'ready_to_delete': True, 'message': '启用的网盘都已存齐，可手动删除登记。'}
