"""Extract progress claims at resource discovery, without verifying remote files."""
import re
import unicodedata


def _counts(pattern, text):
    values, negated = set(), False
    for match in re.finditer(pattern, text):
        prefix = text[max(0, match.start()-10):match.start()]
        if re.search(r'(?:尚未|还未|未|尚没|还没|没有|并未|并非|不是|非|无法|未能|不曾)\s*$', prefix):
            negated = True
        else:
            values.add(int(match[1]))
    return values, negated


def analyze(description, corrections=None):
    if not isinstance(description, str) or not description.strip() or len(description) > 20000:
        raise ValueError('请提供资源说明，长度为 1–20000 字')
    corrections = {} if corrections is None else corrections
    if not isinstance(corrections, dict) or set(corrections) - {'series_status', 'latest_episode', 'total_episodes'}:
        raise ValueError('更新信息修正字段不支持')
    for key, value in corrections.items():
        if key == 'series_status':
            if value not in ('unknown', 'ongoing', 'completed'):
                raise ValueError('作品状态不正确')
        elif value is not None and (type(value) is not int or not (0 if key == 'latest_episode' else 1) <= value <= 100000):
            raise ValueError('集数必须是有效整数')
    text = unicodedata.normalize('NFKC', description).translate(str.maketrans('連載總數結', '连载总数结'))
    latest, negated_progress = _counts(r'(?:更新\s*至|更\s*至|已更新\s*(?:至|到)?)\s*第?\s*(\d{1,6})\s*集', text)
    totals, _ = _counts(r'(?:共|总共|总计|全)\s*(\d{1,6})\s*集', text)
    full, _ = _counts(r'(\d{1,6})\s*集\s*全', text)
    totals |= full
    # "全24集 / 更新至10集" describes a total, not 24 available files.
    if not latest and not negated_progress:
        latest = full or _counts(r'全\s*(\d{1,6})\s*集', text)[0]
    missing = any(not re.search(r'(?:无|没有|并无|不|并非|不是|不存在|已补齐)\s*$', text[max(0, match.start()-10):match.start()])
                  for match in re.finditer(r'缺集|缺(?:少|失)?\s*第?\s*\d+\s*集|不全|未齐|不完整|待补|尚未补齐', text))
    ongoing = bool(re.search(r'连载中?|更新中|未完结|尚未完结', text))
    completed = bool(re.search(r'完结', re.sub(r'(?:尚)?未完结', '', text)))
    status_conflict = ongoing and completed and 'series_status' not in corrections
    series = corrections.get('series_status', 'ongoing' if ongoing else 'completed' if completed else 'unknown')
    conflict = status_conflict
    counts = {}
    for key, values in (('latest_episode', latest), ('total_episodes', totals)):
        counts[key] = corrections.get(key, next(iter(values)) if len(values) == 1 else None)
        if key not in corrections and (len(values) > 1 or any(n > 100000 or n < (0 if key == 'latest_episode' else 1) for n in values)):
            conflict = True
    current, total = counts['latest_episode'], counts['total_episodes']
    if current is not None and total is not None and current > total:
        conflict = True
    if conflict:
        recommendation, reason = 'review', '资源说明中的状态或集数存在冲突，请核对或修正'
    elif missing:
        recommendation, reason = 'watch', '资源说明标注缺集或不完整，建议持续检查或寻找完整来源'
    elif current is not None and total is not None and current < total:
        recommendation, reason = 'watch', '来源仍缺集，建议持续检查；作品已完结时也可寻找完整来源'
    elif series == 'ongoing':
        recommendation, reason = 'watch', '来源说明作品仍在连载，建议创建持续追更任务'
    elif current is not None and total is not None and current == total:
        recommendation, reason = 'once', '来源声明集数已齐，建议单次转存；需核实实际文件后才能结束已有追更'
    else:
        recommendation, reason = 'review', '缺少足够的更新信息，请核对连载状态和集数'
    return {'series_status': series, **counts, 'recommendation': recommendation, 'reason': reason,
            'completion_verified': False, 'evidence': description.strip(),
            'corrected': bool(corrections), 'corrections': corrections,
            'basis': 'source_claim_with_correction' if corrections else 'source_claim'}
